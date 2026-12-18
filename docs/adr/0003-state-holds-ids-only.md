# ADR-0003: Workflow state holds ids, enums and dates, never text

Status: accepted

## Context

LangGraph persists a run's state at every step so that it can pause for a person and survive a crash. The
obvious design keeps retrieved chunks, the question and the draft in state. Then a checkpoint holds document text,
outside row-level security: an approver resuming the run would load text they may not read, a revoked grant would
not remove text already saved, and the checkpointer's tables would need the same protection as the documents.

## Decision

- State (`RunState`) holds ids, enums, dates and counters only. Every node that needs text reads it again from the
  database, as the user who triggered the current segment of the run, under RLS.
- Who is acting, the database, the model and the embedder travel in LangGraph's runtime context, which is not
  checkpointed.
- Results with effects (answers, drafts, outbox rows) are rows keyed by run and attempt or version; a rerun after a
  crash finds the stored row instead of writing or calling the model again.
- The checkpointer connects as `cw_checkpoint`, owns schema `lg`, and has no access to `app`; `cw_app` has no
  access to `lg`.
- Interrupt nodes contain only the interrupt; what a person decides is written through the API, as them, before the
  run resumes. The resume value carries nothing that is trusted.
- Node errors carry codes and ids; their text may be stored as a pending write. A step that raises an error
  leaves the run `stopped` with a short code (`runs.stop_code`), never the error's message. A run is `running`
  while a segment runs, so one whose process ended mid-step stays `running`. Either can be retried from its last
  checkpoint (`POST /runs/{id}/retry`), as the user who retries; steps with effects find their stored rows. The
  checkpoint, not the status column, says whether a run is paused: a run is `waiting` exactly while it is.
- A user who may see an open run can hand it to a person (`POST /runs/{id}/handoff`): it becomes `needs_human`, a
  closed status nothing moves again, and the case can start a new run. This is allowed between pauses (a run whose
  step keeps failing) and at a pause (an officer abandons a draft before or after the facts). The move and its audit
  row, with the session's user as actor, are one definer function (`app.hand_run_to_person`). The web run page
  offers it in both cases. The database also refuses an approval or a queued letter on a closed run.
- `needs_human` is final, like `done` and `failed`: the database refuses to move a run out of it, and every action
  re-reads the run once it holds the run's lock, so a handoff that commits meanwhile is never undone.
- One request moves a run at a time, from its checks through its writes to the end of the segment, under a
  Postgres session lock on the run; another request meanwhile gets `409 run_busy`. A process that dies releases
  the lock with its connection, so a retry of a run left `running` finds it free.
- The agent's tool-calling loop runs inside one node, so tool results (document text) live only in that loop's
  memory.

## Alternatives considered

- **Text in state, checkpoints encrypted.** Encryption protects the disk, not the reader: whoever can resume the run
  decrypts it. Kept as a possible second layer, not the boundary.
- **Text in state, scrubbed on interrupt.** Every new node is a chance to forget the scrub, and errors and pending
  writes are saved outside the node's control.

## Consequences

- `tests/test_checkpoints.py` runs every workflow and searches every checkpoint table for canaries, questions,
  complaints, answers and letters; a positive control that puts text in state must be caught.
- Nodes re-read text, which costs queries; at this size it is negligible.
- A crash at any of seven points in the complaint workflow still queues exactly one letter
  (`tests/test_complaint.py`). A step that fails stops the run with its code, and a retry finishes it with one
  draft (`tests/test_api.py`, and in the browser `e2e/unhappy.spec.ts`).
