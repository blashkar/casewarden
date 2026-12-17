# ADR-0007: Confirmed facts are attributed, audited, and bound to the letter

Status: accepted

## Context

A complaint letter quotes the policy in force on the incident date, and the officer, not the model, confirms
the complaint type and that date. The confirmation itself needs protecting: otherwise nothing records who
confirmed the facts or when, any reader of the case could change them silently, and a letter approved under one
set of facts could still be queued after they changed.

## Decision

- `complaints.confirmed_by` and `confirmed_at` are set by a trigger from the session's user and the clock; the
  app role cannot write them. Every change writes an audit row `facts_confirmed` with the old and new type and
  date. These are an enum and a date, never complaint text.
- Every change to the facts increments `facts_version`, so a change and its revert (A, B, A) still differ.
- A draft can be written only once the facts are confirmed. The writer states the facts it rendered the letter
  from (`facts_type`, `facts_event_date`, `facts_version`), and the insert trigger refuses them if they are not
  the current ones ("facts changed while drafting"). It compares and never copies, because a copy taken at
  insert would record facts the body was never built from if they were corrected while the model was writing.
- Retrieval records the `facts_version` its sources were found for. The draft node checks it before writing, and
  when the facts have changed, at that point or at the insert, the run goes back to retrieval, within the retry
  policy. The redraft therefore quotes sources found for the new date, never ones found for the old.
- As a second line, the insert trigger refuses a draft that quotes a policy version not in force on its
  `facts_event_date`.
- `app.letter_still_valid(draft)` requires the draft's stated facts and version to equal the case's current
  ones, as well as per-case clearance (ADR-0006). It is checked at enqueue, at the dispatcher's claim and when it
  reads the body, so a change at any point before sending stops the letter: refused before queueing, held after.
- Facts may still be corrected while a run is open. Freezing them would turn a typo into a dead run. A
  correction invalidates every letter written from the old facts. Changing them back does not revive those
  letters, because the version has moved on; a new draft is written from the reverted facts.
- A case has one open complaint run at a time (running, waiting or stopped), enforced by a partial unique index.
  Two open runs would share the case's facts, so confirming them in one would void the other's letter. Starting
  again while one is open answers `409 run_open` with its id; once it is done or handed to a person, a new run
  may start.

## Consequences

- Tests: the database records who confirmed and when, and the caller cannot write either; changes are audited
  with old and new values; the snapshot is the database's, not the caller's; no draft exists before
  confirmation; stale stated facts are refused; changes after the draft, after approval and after queueing are
  each stopped; a revert does not revive an old approval; a change made while the model is writing makes the
  run retrieve again and redraft from the new facts, quoting the policy in force on the new date; a draft quoting
  a policy version not in force on its facts date is refused; a case has one open run; and controls show the
  stale letter queued, the change unaudited, and the copying trigger recording facts the body never used, once
  each rule is removed.
- The validity check reads the complaint on every enqueue and claim, a single indexed row.
