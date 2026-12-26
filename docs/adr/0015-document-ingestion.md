# ADR-0015: Documents are ingested in one transaction, by a role that can do nothing else

Status: proposed

## Context

Every document, chunk and grant comes from the synthetic world, loaded by `casewarden-seed`, which replaces all of
them at once. A real deployment adds documents one at a time, while people are asking questions and letters are
waiting for approval or sending. An added document must not be half visible to a search, must not reach anyone
before it has grants, must not make two versions of one policy in force on the same day, and must not change the
policy in force under a letter that is approved but not yet sent.

The schema already holds what a version needs: a policy is a document with a `policy_key` and a validity range
`[valid_from, valid_to)`, where `valid_to` is exclusive (searches use `valid_to > as_of`, and a gist exclusion on
`daterange(valid_from, valid_to)` refuses two versions of one key in force on the same day). Draft insertion checks
that every quoted policy is in force on the facts date (005); dispatch re-checks clearance and facts
(`app.letter_still_valid`), but not the policy's dates.

## Decision

- **One command, one role.** `casewarden-ingest <file> --manifest <manifest>` reads a plain-text or Markdown file
  and a small manifest: `kind` (`policy`, `call_notes`, `fraud_file`, `letter_template`), `title`, `policy_key` for a
  policy, `case_id` for a case document, `valid_from`, optionally `valid_to`, and the groups to grant. It connects as
  a new role, `cw_ingest`, with no table rights at all: only EXECUTE on one SECURITY DEFINER function,
  `app.ingest_document(...)`, owned by `cw_acl`. No HTTP route and no app-role capability: officers do not upload.
- **One transaction, so nothing is half visible.** The file is chunked with the seed's `chunk()` and each chunk is
  embedded with the configured embedder first, outside any transaction (the stored model name must match
  `check_embedder`'s, or the ingest refuses). Then one call to `app.ingest_document` inserts the document, its chunks
  with their vectors, its grants and, for a new policy version, its predecessor's new end date, and writes one
  audit row (`document_ingested`: who, the document id and the content's SHA-256, never text). Until it commits, no
  search sees any of it; if it fails, nothing remains.
- **Grants come with the document.** The function refuses an empty group list, so a document is never stored
  without grants, and grants are never written without their document. `customer_cleared` is false unless the
  manifest says true; clearing a document for customer letters later is a separate, audited command
  (`casewarden-clear`), run by an operator, not part of ingestion.
- **Versions meet end to end.** A new version of a policy is a new document with the same `policy_key`. If the key
  has a version in force with no end, or one that ends after the new start, its `valid_to` becomes the new
  version's `valid_from`, exactly, in the same transaction: since `valid_to` is exclusive, the old version is in
  force up to the day before and the new one from its first day, with no day uncovered and none doubled. A version
  is never edited in place (an approved letter's hash covers the text it quotes); a correction is a new version.
- **A back-dated version never undercuts a letter waiting to be sent.** Shortening a predecessor would leave any
  approved letter that quotes it, and whose facts date falls on or after the new start, quoting a policy no longer
  in force on that date. Before changing the predecessor's dates, the function looks for drafts that quote it, are
  approved at their current hash or queued, are not sent, and have `facts_event_date >= valid_from` of the new
  version. If there is one, the ingest is refused, naming the run, and nothing is written. The operator either
  chooses a later `valid_from` or has the letter handed to a person first.
- **Idempotent.** The document id is derived from the content's SHA-256 and, for a policy, its key and
  `valid_from`; running the same manifest and file again changes nothing and says so.

## Alternatives considered

- **Ingesting through the app role.** It would give the role that serves every request the right to create
  documents and grants. A separate role with one function keeps that power out of the request path.
- **Holding affected letters instead of refusing.** It would let an ingest silently stop letters a manager already
  approved. Refusing, by name, leaves that decision to a person.
- **A staging table and a publish step.** It adds a second state to every query. One transaction already gives
  all-or-nothing visibility.
- **Setting the predecessor's end to the day before.** With an exclusive `valid_to`, that leaves one day with no
  version in force.

## Consequences

- One migration: the role, the definer function, the audit action, and `cw_ingest` added to the roles
  `casewarden-migrate` creates and to the compose secret check. A new `CW_INGEST_PASSWORD`, held by no service.
- Not in this design: file conversion (PDF, Word), OCR, an upload page, inferring grants, deleting documents
  (withdraw clearance instead: an approved letter's sources must stay), and re-embedding the corpus after a model
  change (`make reset` covers that).
- Tests: a document is invisible to a concurrent search until its ingest commits, and absent after a failed one;
  versions of a key meet end to end and the exclusion still holds; a back-dated version that would undercut an
  approved unsent letter is refused, naming the run, with nothing written, and one that does not is accepted; an
  empty group list and an embedder mismatch are refused; a second run of the same manifest changes nothing; the
  audit row holds no text; `cw_ingest` can read and write nothing directly.
