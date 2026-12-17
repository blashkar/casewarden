# ADR-0002: A letter's approval is final once it is queued

Status: accepted

## Context

A draft letter is approved or rejected by a manager who is not its author, and an approved draft is written to
the outbox, from which a dispatcher sends it. Two ways a rejected letter could still be sent
have to be closed:

1. **Late rejection.** Priya approves and the letter is queued; Tom then rejects. The outbox check ran only when
   the row was inserted, so the queued letter stayed queued.
2. **Concurrent rejection.** Tom's rejection is inserted but not yet committed while Priya's enqueue runs. Under
   READ COMMITTED the enqueue trigger cannot see the uncommitted rejection; both commit.

## Decision

- Both triggers (on approvals and on the outbox) first take a transaction-scoped advisory lock on the draft
  (`app.lock_draft`). Decisions and enqueues for one draft are serialised; each check runs after the other
  transaction has committed or rolled back, and sees its result.
- Once a draft has an outbox row, its decision is **frozen**: further approvals and rejections are refused.
- A rejection that commits first blocks the enqueue for good.

Changing one's mind after a letter is queued is a separate, audited recall action (not built yet), not a late
rejection that the dispatcher has to notice.

## Alternatives considered

- **Treat a late rejection as a recall** that the dispatcher re-checks (`FOR UPDATE SKIP LOCKED` plus the
  approval check) just before sending. Keeps the door open longer, but every sender must remember the check, and
  "rejected after queued" becomes a normal state with its own edge cases (partly sent batches, retries).
- **SERIALIZABLE isolation** for these transactions. Correct, but pushes retry handling into every caller, and a
  forgotten isolation level silently reopens the race. The lock lives in the trigger, so no caller can forget it.
- **Row lock on the draft** (`SELECT ... FOR UPDATE`). Would need UPDATE rights on drafts, which the app role
  deliberately lacks (drafts are append-only).

## Consequences

- Tests: late approve and late reject are refused; a two-connection test holds an uncommitted rejection and
  shows the enqueue blocks, then fails. A positive control replaces the lock with a no-op and shows the same race
  queues a rejected letter.
- The lock is per draft, so contention is limited to people acting on the same letter.
- The dispatcher can only move a letter from queued to sent, once (`dispatch_send` policy); it cannot set a sent
  letter back to queued.

## Amendment: one letter per run, latest version only, re-checked when queued and sent

Four more ways a wrong letter could be queued have to be closed: a superseded but approved version, a second
letter from the same run, an approval kept after the approver lost their role, and a letter citing a document
not cleared for customers (the purpose rule guards reads only). Decided:

- The lock is per **run**, not per draft, and is also taken when a new version is drafted, so drafting,
  deciding and enqueueing for one run never check concurrently.
- A run queues at most one letter (`UNIQUE (run_id)` on the outbox), and only its latest version. Writing a new
  version voids the earlier approvals in effect, because approvals bind to a version, and a superseded version
  can be neither approved nor queued. After a letter is queued the run takes no new versions.
- At enqueue, the approval is re-checked against current state: the approver is still a manager, not the
  author, and can still read the case and every source.
- Drafts are written only under the `customer_letter` purpose and may cite only customer-cleared documents.
  Clearance is checked again at enqueue and by the dispatcher at send time, since it can be withdrawn.

## Dispatch: claim, then send, then mark

A dispatcher that reads a queued letter, sends it, and only then fails to mark it sent has already sent it.
So sending is a state machine, enforced by a trigger on the outbox:

| From | To | Only when |
|---|---|---|
| queued | sending | every source is still cleared (the claim; `FOR UPDATE SKIP LOCKED`) |
| queued, sending | held | the letter is no longer valid (a lost clearance, or changed facts: ADR-0007); never sent |
| sending | sent | the sender accepted it |
| sending | failed | the sender kept failing (`max_attempts`) |
| sending | sending | the claim's lease (`app.claim_lease()`, 10 minutes) has expired |

Nothing leaves `sent`, `held` or `failed`. The trigger, not the caller, sets `claimed_at`, `attempts` and
`sent_at`; the dispatcher may update `status` only. Held, failed and sent-after-revocation moves write audit
rows. The dispatcher role reads a letter's body only while the letter is claimed and every source is still
cleared, so clearance withdrawn between claim and send leaves nothing to send: the letter is held.

A live claim belongs to its dispatcher: no other dispatcher takes it over or holds it, and the owner holds it
itself when it finds the body unreadable. Others hold only queued letters and expired claims. A dispatcher
marks a letter sent, held or failed only while the claim is still its own (the `claimed_at` it claimed with).
If its claim expired during a slow send and another dispatcher then held the letter, or marked it failed, the
sender has accepted it all the same: the first dispatcher records it once per run as `sent_after_revocation`
(`sent_after_hold` or `sent_after_failure`) through `app.record_sent_after_hold`.

The outbox id is the idempotency key; a crash between send and mark resends with the same key, and the sender
is expected to deliver once per key (the fake sender in the tests does). The window between reading the body
and the sender accepting it cannot be closed by the database; it is as short as one call.
