# ADR-0015: Documents are ingested in one transaction, by a role that can do nothing else

Status: proposed

## Context

Every document, chunk and grant comes from the synthetic world, loaded by `casewarden-seed`, which replaces all of
them at once. A real deployment adds documents one at a time, while people ask questions and letters wait for
approval or sending. An added document must not be half visible to a search, must not reach anyone before it has
grants, must not make two versions of one policy in force on the same day or leave a day with none, and must not
leave a letter on its way to a customer quoting a policy no longer in force on its facts date.

The schema already holds what a version needs. A policy is a document with a `policy_key` and a validity range
`[valid_from, valid_to)`: `valid_to` is exclusive (searches use `valid_to > as_of`), and a gist exclusion on
`daterange(valid_from, valid_to)` refuses two versions of one key in force on the same day. Draft insertion checks
that every quoted policy is in force on the facts date (005). Enqueue (`app.check_outbox`), the dispatcher's claim
and its reading of the body re-check a letter through `app.letter_still_valid`: clearance and facts, but not the
policy's dates.

## Decision

### The guarantee for letters

- **A letter whose quoted policy is no longer in force on its facts date is never sent.** `app.letter_still_valid`
  also requires every quoted policy to be in force on the draft's `facts_event_date` (`cw_acl` already reads
  `valid_from` and `valid_to`, 005). Enqueue, claim and the body read all call it, so whatever changes a policy's
  dates (this ingest, a later correction, a manual fix) and whichever commits first, the letter stops visibly:
  - refused at enqueue: the approval step's existing handling hands the run to a person, and the run page says
    "Handed to a person: the letter could not be completed automatically";
  - after the claim: the dispatcher holds it, and the run page says it was not sent and that a new reply can be
    started from the case, with the reason widened to "a quoted policy changed its dates";
  - never a `500`.
- **The ingest refuses early, by name.** Before it shortens a predecessor, the ingest looks for drafts that quote
  it, are approved at their current hash or queued, are not sent, and have a facts date on or after the new
  version's `valid_from`. If there is one, it refuses, naming the run, and writes nothing. This is the early,
  readable warning; the check in `app.letter_still_valid` is what holds when an approval or enqueue commits at the
  same moment.
- **Only two ingests of one key are serialised,** by a transaction advisory lock on the `policy_key`, so they cannot
  both read the same predecessor. The function takes it in a statement of its own, before any helper reads, so each
  read (a new snapshot per statement, under read committed) sees what the previous ingest of the key committed.
  Drafts, approvals and enqueue take no new lock (see Alternatives).

### Ingestion

- **One command, two roles.** `casewarden-ingest <file> --manifest <manifest>` connects as a new login role,
  `cw_ingest`, whose only right is EXECUTE on `app.ingest_document(...)`. The function is SECURITY DEFINER and owned
  by a new NOLOGIN role, `cw_ingest_owner`, not by `cw_acl`: the functions the app can call gain no write access to
  documents. `cw_ingest_owner` has no BYPASSRLS. Column grants limit what it may write: INSERT on `documents`,
  `chunks` and `document_grants`, UPDATE (`valid_to`) and UPDATE (`customer_cleared`) on `documents`, and INSERT on
  the audit table. The content tables force row-level security, so policies of its own choose the rows:
  - **Reads go through `cw_acl` helpers, never the owner's own queries.** Under forced row-level security a query
    with no policy sees no rows and raises nothing, so a check written as the owner's own SELECT would pass by
    finding nothing. Every check reads through a STABLE SECURITY DEFINER helper owned by `cw_acl` (which bypasses
    row-level security, as its other helpers do), callable only by `cw_ingest_owner`: the letters a version would
    undercut, the predecessor and successor of a key on a date, a stored document's submitted values, whether each
    group and case exists, whether a group has a grant on a case, and the stored vectors' embedding models. The
    owner then reads no content table itself.
  - **Writes are chosen by a transaction setting.** A policy cannot see the function's arguments, so the function first
    sets `app.ingest_key` for its own transaction (`set_config(..., true)`), and the owner's SELECT and UPDATE policies
    on `documents` admit only policy rows whose `policy_key` equals it (an UPDATE with a WHERE clause needs both).
    Clearance has a row rule of its own: `app.set_clearance` sets `app.clear_document` to the one document's id, and a
    second pair of policies admits only that row, of any kind, so a customer's own call notes, which letters may quote
    (ADR-0006), can be cleared too. It raises an error if it updated no row. Its INSERT policies admit any new row its
    function writes, and its audit policy only its own actions. Nothing else can make the setting matter:
    `cw_ingest_owner` cannot log in and acts only inside its own functions, which set the key themselves before writing;
    `cw_ingest` can call `set_config` but has no right on any table, so a key it sets selects nothing for it.
  - **Ownership and reach.** `casewarden-migrate` hands every other definer function in `app` to `cw_acl`
    (`hand_definers`), with an explicit exception for the two owned by `cw_ingest_owner`. No HTTP route, and no
    capability of the app role: officers do not upload.
- **Nothing is half visible.** The file is chunked with the seed's `chunk()` and each chunk is embedded with the
  configured embedder before any transaction. One call to `app.ingest_document` then inserts the document, its
  chunks with their vectors, its grants and, for a new policy version, its predecessor's new end date, and writes
  one audit row. Until it commits, no search sees any of it; if it fails, nothing remains. The function checks that
  the embedding model named by the command matches the one the stored vectors were made with, so a mismatch is
  refused inside the transaction too. That is a consistency check on the name, not a guarantee: vectors made by
  another model under the right name would pass it.
- **Versions meet end to end, by these rules.** For one `policy_key`, a gap is a day with no version in force
  between the key's first start and its last end; the days after the last end are not a gap, they are the policy's
  retirement, and moving that date earlier needs `ends_the_policy: true` in the manifest. With P the version in
  force on the new version's start (its predecessor) and S the first version starting after it (its successor):

  | New version | Result |
  |---|---|
  | The key's first version | Accepted, with its end as given (open if none) |
  | Starts after P's start, no end given, no S | Accepted; P's end becomes the new start; the new one is open |
  | Starts after P's start, no S, ends no earlier than P did (P had an end) | Accepted; P's end becomes the new start |
  | Starts after P's start, no S, ends earlier than P did (or P was open) | Refused, unless `ends_the_policy: true`: then accepted, and the policy is retired from its end |
  | Starts after P's start, with S, no end given | Accepted; P's end becomes the new start, and the new one ends at S's start |
  | Starts after P's start, with S, ends exactly at S's start | Accepted |
  | Starts after P's start, with S, ends before or after S's start | Refused: a gap, or two versions in force on one day |
  | Starts before the key's first version, no end given | Accepted; it ends at that version's start |
  | Starts before the key's first version, ends before or after that start | Refused: a gap, or an overlap |
  | Starts on the same day as an existing version | Refused: that one cannot be shortened to nothing; a correction takes effect from a later day |
  | Starts exactly at the end of a retired policy's last version | Accepted: no day is left uncovered |
  | Starts after the end of a retired policy's last version | Refused: a gap, unless `reinstates_the_policy: true`: then accepted, and the days between stay without a version |

  A version is never edited in place: an approved letter's hash covers the text it quotes. Every row is a test.
- **Inputs are checked by name.** Refused: an unknown group; an unknown `case_id`; a `case_id` on a policy, or none
  on `call_notes` or a `fraud_file`; `valid_to` not after `valid_from`; an empty file; text that is not UTF-8, or
  holds a NUL or a lone surrogate; more than 1 MB of text, more than 500 chunks, or a chunk longer than the
  embedder accepts. `letter_template` documents are not ingested until something chooses among their versions.
- **Grants come with the document, and clearance never does.** The group list must not be empty. A grant on a case
  document to a group with no grant on its case (a group that could then find the text through policy questions,
  as the demo's fraud team does on purpose) needs `grants_beyond_case: true` in the manifest, and the audit row
  records it. Ingestion never sets `customer_cleared`.
- **Clearance is a separate command, and the window before it is stated.** `casewarden-clear <document> --cleared
  true|false` connects as its own login role, `cw_clear`, whose only right is EXECUTE on `app.set_clearance(...)`,
  owned by `cw_ingest_owner`, which may update that column through its column grant. It clears a document for customer
  letters or withdraws that clearance (instead of deleting a document), and writes `clearance_changed` with the old
  and new value; withdrawal stops letters through the existing clearance check in `app.letter_still_valid`. Its
  password, `CW_CLEAR_PASSWORD`, is not the ingest's. Held by one person, the two passwords separate the acts only
  in the record, not as a control. A new policy version arrives uncleared while its predecessor ends at once, so
  until it is cleared, a letter whose facts date falls in its range has no cleared policy in force to quote: drafting
  it hands the run to a person, and the run page says so. That is the intended failure; `casewarden-ingest` prints
  it after every policy version, with the `casewarden-clear` command to run next.
- **Idempotent, and never a false success.** The document id is derived from `kind`, `case_id`, `policy_key`,
  `valid_from` and the content's SHA-256, so the same call-note text on two cases makes two documents. The document
  keeps the values its ingest was submitted with (title, the end as submitted or none, groups, the confirmations),
  apart from its current dates, which later versions may change. Running the same manifest and file again changes
  nothing and says so, even after a successor has set the document's end; a rerun whose submitted values differ
  is refused, naming the difference.
- **Who is recorded.** The audit row (`document_ingested`) holds the document id, the content hash and whether
  grants reach beyond the case, never text. `cw_ingest` acts for no signed-in user, so `actor` is NULL, as for the
  dispatcher's events, and the row records that the ingest role did it. Who ran the command is outside the
  database: anyone holding `CW_INGEST_PASSWORD` can add documents. When ingestion is built, the threat model lists
  this under "Not protected". The audit table's allowed actions gain `document_ingested`, which only
  `cw_ingest_owner` may write.

## Alternatives considered

- **One lock taken by ingest, draft insertion, approval and enqueue.** It would serialise them, but every approval
  and enqueue would pay for it, and it would still leave a manual date change unguarded. The date check in
  `app.letter_still_valid` covers every path that changes dates; no order of commits gets a letter past it.
- **Ingesting through the app role, or owning the function as `cw_acl`.** Either gives the roles that serve
  requests the right to create documents and grants.
- **BYPASSRLS for the owner.** Narrow policies keep the owner to exactly the rows and columns it writes.
- **Holding affected letters instead of refusing the ingest.** It would let an ingest silently stop letters a
  manager approved. The refusal names the run, and the date check still holds the letter if one slips through.
- **A staging table and a publish step.** It adds a second state to every query; one transaction already gives
  all-or-nothing visibility.
- **Ending the predecessor the day before.** With an exclusive `valid_to`, that leaves a day with no version in
  force.
- **An operator named in the manifest as `actor`.** The database could only trust the command's claim, so the
  record would look stronger than it is.

## Consequences

- One migration: the roles (`cw_ingest`, `cw_clear`, `cw_ingest_owner`), the two functions, the read helpers
  owned by `cw_acl`, the narrow policies,
  the audit actions, a column for the submitted values, the date check in `app.letter_still_valid`, and the
  `hand_definers` exceptions. `cw_ingest` and `cw_clear` join the roles `casewarden-migrate` creates and the compose
  secret check; `CW_INGEST_PASSWORD` and `CW_CLEAR_PASSWORD` are held by no service.
- Left out: file conversion (PDF, Word), OCR, an upload page, inferring grants, `letter_template` documents,
  deleting documents (withdraw clearance instead: an approved letter's sources must stay), and re-embedding the
  corpus after a model change (`make reset` covers that).
- Tests:
  - a document is invisible to a concurrent search until its ingest commits, and absent after a failed one;
  - every row of the versions table, accepted or refused as it says, and the exclusion still holds;
  - a back-dated version that would undercut an approved unsent letter is refused, naming the run, with nothing
    written;
  - with two connections, in both orders, an ingest and an approval or enqueue of an affected letter: the letter is
    refused at enqueue (the run handed to a person) or held at claim, never sent, never a `500`;
  - the dispatcher holds a queued letter whose quoted policy's dates changed;
  - two ingests of one key at once are serialised;
  - every input refusal above, by name; an embedder mismatch, inside the function too;
  - a grant beyond the case needs the confirmation, and the audit row records it;
  - a rerun changes nothing, also after a successor set the document's end and for a version whose end defaulted
    to a later one's start; a rerun with different submitted values is refused naming the difference; the same text
    on two cases makes two documents;
  - a letter whose facts date falls in an uncleared new version's range is handed to a person, with that on the run
    page; after `casewarden-clear` it can be drafted; withdrawing clearance holds a queued letter;
  - `casewarden-clear` clears and withdraws a policy and a customer's call notes, a clearance never reaches another
    document, and one naming no document fails loudly;
  - `cw_clear` can change `customer_cleared` and nothing else, through its function only; `cw_ingest_owner` cannot
    update any other column of a document (its title, say) or any row its policies do not choose;
  - the audit row holds no text;
  - positive controls: with the undercut helper, the predecessor helper or the submitted-values helper replaced by
    one that finds nothing, the undercut, version and rerun tests fail; with the key setting left unset, the
    predecessor's end is not updated and the ingest fails rather than leave an overlap;
  - `cw_ingest` can do nothing but EXECUTE its function, `cw_ingest_owner` nothing beyond its policies, and every
    other definer function in `app` is owned by `cw_acl`.
