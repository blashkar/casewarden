# Security policy

casewarden is a reference implementation of permission-aware retrieval and agent workflows. All data in this
repository is synthetic, and the stack is built to run on a local machine, with every port published on loopback
only.

## Supported versions

Fixes go to the latest release and to `main`. Older 0.x releases are not patched.

## Reporting a vulnerability

Please report privately through GitHub: **Security → Report a vulnerability** on this repository. Do not open a
public issue for a security problem.

Reports are most useful when they include the invariant at stake (see the [threat model](docs/threat-model.md),
I1–I8), the steps to reproduce against the local stack (`make up`), and what you expected to happen.

## In scope

- Anything that lets a user read a document, case, draft or answer outside their grants, through the API, the MCP
  server, the web app or the database roles.
- Anything that sends a letter without a verified draft and a valid human approval, sends it twice, or sends it
  after its basis changed.
- Token handling: forging, replaying beyond its lifetime, or acting as another user.
- Text from documents or questions reaching checkpoints, logs, traces or error bodies.

## Out of scope

The threat model's "Not protected" section: a compromised agent service or database owner, text already sent to a
model, and the gap between a verified quote and the reasoning built on it. Also out of scope: the demo login,
which is enabled only for the local stack.
