# ADR-0006: A letter quotes policies and its own customer's case, nothing else

Status: accepted

## Context

Documents carried one flag, `customer_cleared`, and every check read it as "may be shown to a customer". For a
policy that is right. For a case document it is wrong: Jon's call notes may be shown to Jon, never to Maria. Review
found that letter retrieval searched every case the officer could read, and that the database accepted, approved
and queued a letter to Maria quoting Jon's notes.

## Decision

A letter's sources must all be customer-cleared, and each must be either a policy (no case) or a document of the
letter's own case. One SECURITY DEFINER function, `app.letter_sources_ok(case, sources)`, states the rule, and it is
checked when the draft is written (insert policy), when it is queued (outbox trigger), when the dispatcher claims
it and when it reads the body. Letter retrieval passes the case to `retrieval.search`, which leaves other cases'
documents out before ranking. Staff questions (internal purpose) are not scoped this way; RLS alone decides.

Letters may quote the customer's own cleared call notes as well as policies. Quoting only policies would be safer
still, but a reply that cannot refer to what the customer told us is a worse reply; the call notes are written to
be shareable with that customer and are marked so.

## Consequences

- Tests: a cross-case draft is refused, with a control that restores the global reading of the flag; a cross-case
  draft inserted past the write rule is still refused at enqueue; retrieval for every customer's complaint stays in
  their case; each customer's letter quotes only their case and policies and carries no other case's canary; a
  Hypothesis property checks the function against a Python oracle.
- The write-rule property test's oracle now applies the per-case rule.
