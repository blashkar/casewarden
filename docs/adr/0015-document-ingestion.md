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
  both read the same predecessor. Drafts, approvals and enqueue take no new lock (see Alternatives).

### Ingestion

- **One command, two roles.** `casewarden-ingest <file> --manifest <manifest>` connects as a new login role,
  `cw_ingest`, whose only right is EXECUTE on `app.ingest_document(...)`. The function is SECURITY DEFINER and owned
  by a new NOLOGIN role, `cw_ingest_owner`, not by `cw_acl`: the functions the app can call gain no write access to
  documents. `cw_ingest_owner` has no BYPASSRLS; the content tables force row-level security, so it gets narrow
  policies of its own: INSERT on `documents`, `chunks` and `document_grants`, UPDATE of `valid_to` only on a policy
  version of the key being ingested, SELECT of what the checks above read, and INSERT of its own audit action.
  `casewarden-migrate` hands every other definer function in `app` to `cw_acl` (`hand_definers`), with an explicit
  exception for this one. No HTTP route, and no capability of the app role: officers do not upload.
- **Nothing is half visible.** The file is chunked with the seed's `chunk()` and each chunk is embedded with the
  configured embedder before any transaction. One call to `app.ingest_document` then inserts the document, its
  chunks with their vectors, its grants and, for a new policy version, its predecessor's new end date, and writes
  one audit row. Until it commits, no search sees any of it; if it fails, nothing remains. The function checks that
  the embedding model it is given matches the one the stored vectors were made with, so a mismatch is refused inside
  the transaction too, not only by the command beforehand.
- **Versions meet end to end.**
  - A new version of a key in force with no end, or ending after the new start, sets that predecessor's
    `valid_to` to the new `valid_from`, exactly: with `valid_to` exclusive, no day is uncovered and none doubled.
  - A version placed before a later existing one must end no later than that one's start; without a `valid_to` it
    ends exactly there, and with a later one it is refused.
  - A version that starts on the same day as an existing one is refused: that one cannot be shortened to nothing.
    A correction takes effect from a later day.
  - A new version that would end before its predecessor's original end, leaving days with no version in force, is
    refused.
  - A version is never edited in place: an approved letter's hash covers the text it quotes.
- **Inputs are checked by name.** Refused: an unknown group; an unknown `case_id`; a `case_id` on a policy, or none
  on `call_notes` or a `fraud_file`; `valid_to` not after `valid_from`; an empty file; text that is not UTF-8, or
  holds a NUL or a lone surrogate; more than 1 MB of text, more than 500 chunks, or a chunk longer than the
  embedder accepts. `letter_template` documents are not ingested until something chooses among their versions.
- **Grants come with the document, and clearance never does.** The group list must not be empty. A grant on a case
  document to a group with no grant on its case (a group that could then find the text through policy questions,
  as the demo's fraud team does on purpose) needs `grants_beyond_case: true` in the manifest, and the audit row
  records it. Ingestion never sets `customer_cleared`; every clearance goes through a separate command,
  `casewarden-clear`, which writes its own audit row.
- **Idempotent, and never a false success.** The document id is derived from `kind`, `case_id`, `policy_key`,
  `valid_from` and the content's SHA-256, so the same call-note text on two cases makes two documents. Running the
  same manifest and file again changes nothing and says so; if the stored document differs from the manifest (its
  title, `valid_to`, groups or confirmation), the ingest is refused, naming the difference.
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

- One migration: the two roles, the function, the narrow policies, the audit action, the date check in
  `app.letter_still_valid`, and the `hand_definers` exception. `cw_ingest` joins the roles `casewarden-migrate`
  creates and the compose secret check; a new `CW_INGEST_PASSWORD` is held by no service.
- Left out: file conversion (PDF, Word), OCR, an upload page, inferring grants, `letter_template` documents,
  deleting documents (withdraw clearance instead: an approved letter's sources must stay), and re-embedding the
  corpus after a model change (`make reset` covers that).
- Tests:
  - a document is invisible to a concurrent search until its ingest commits, and absent after a failed one;
  - versions meet end to end; a version before a later one ends at its start; a same-day start, a later explicit
    end and a gap are refused; the exclusion still holds;
  - a back-dated version that would undercut an approved unsent letter is refused, naming the run, with nothing
    written;
  - with two connections, in both orders, an ingest and an approval or enqueue of an affected letter: the letter is
    refused at enqueue (the run handed to a person) or held at claim, never sent, never a `500`;
  - the dispatcher holds a queued letter whose quoted policy's dates changed;
  - two ingests of one key at once are serialised;
  - every input refusal above, by name; an embedder mismatch, inside the function too;
  - a grant beyond the case needs the confirmation, and the audit row records it;
  - a rerun changes nothing, and a rerun with different metadata is refused naming the difference; the same text on
    two cases makes two documents;
  - the audit row holds no text;
  - `cw_ingest` can do nothing but EXECUTE the function, `cw_ingest_owner` nothing beyond its policies, and every
    other definer function in `app` is owned by `cw_acl`.
