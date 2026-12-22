# ADR-0013: Agent tokens signed with a key only the web server holds

## Context

Every call to the agent service (the API and the MCP server) carries a 60-second token naming the user it acts for;
identity comes from nowhere else. The tokens were HS256: the web server, which mints them, and the agent service,
which checks them, held the same secret, so whatever could check a token could also mint one for any user.

## Decision

- **Ed25519 (EdDSA).** The web server signs agent tokens with a private key. The API and the MCP server verify them
  with the public key and hold nothing that can sign.
- **The verifier chooses the algorithm.** The service accepts `EdDSA` only, whatever a token's header says, so an
  HS256 token (including one keyed with the public key, the classic algorithm confusion) and an unsigned (`none`)
  token are refused. It also requires the agent audience, a current `exp`, a lifetime of at most 60 seconds and a
  user id as subject.
- **Key ids.** Keys are JSON Web Keys (RFC 8037) whose `kid` is the RFC 7638 thumbprint of the public key. A token
  names its key in its header; a token with no `kid`, or one the verifier does not hold, is refused.
- **Rotation.** A verifier holds the current public key and, during a rotation, the previous one: at most two.
  New verify keys go to the API and the MCP server first, then the new signing key to the web server, and the
  previous key is dropped a few minutes later, since a token lives 60 seconds. On a suspected exposure both are
  replaced at once. `casewarden-agent-keys` makes a pair (and with `--keep-current`, the overlapping set).
- **Where keys live.** `CW_AGENT_SIGNING_KEY` (web server) and `CW_AGENT_VERIFY_KEYS` (API, MCP server), each from
  the environment or from a file named by `..._FILE`; never committed. The local stack makes a pair into `.env` on
  first run (`make keys`, part of `make up` and `make e2e`) and never replaces one. CI makes a throwaway pair for
  each run.
- **Who holds what is enforced.** The API and the MCP server refuse to start if a signing key is set.
  `scripts/check-compose-secrets.sh` (in CI) fails if any service but the web server's gets the signing key, if a
  verifier lacks the public keys, or if a shared token secret appears anywhere.
- **The browser session is separate.** The session cookie keeps its own secret (HS256, web server only), its own
  audience and its own algorithm, so a session can never pass as an agent token, nor the reverse.

## Consequences

- A compromised API or MCP server cannot mint tokens. A compromised web server still can, for any user, until its
  key is rotated: it is the component that vouches for who is logged in (docs/threat-model.md).
- Tests: `tests/test_api.py` refuses HS256 (with a shared secret, and keyed with the public key), `none`, another
  key, an unknown or missing key id, the web audience, an expired or too-long token and a non-UUID subject, with a
  well-formed token as the control; `tests/test_tokens.py` checks what a verifier may hold (public Ed25519 keys
  only, one or two, unique key ids), rotation, the key command and the refusal to start with a signing key;
  `apps/web/tests/tokens.test.ts` checks the web server's tokens verify with the public key alone.
