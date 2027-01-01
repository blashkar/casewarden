# Security policy

casewarden is a reference implementation of permission-aware retrieval and agent workflows. All data in this
repository is synthetic, and the stack is built to run on a local machine, with every port published on loopback
only.

## Supported versions

Fixes go to the latest release and to `main`. Older 0.x releases are not patched.

## How dependencies are checked

CI scans both container images (Trivy) and audits the locked Python and npm dependencies (pip-audit, pnpm audit) on
every change and weekly, and keeps an SBOM of each image as a build artifact. The Python audit includes optional
dependency groups, such as the reranker's, which the images leave out. A finding with a fixed version fails the build;
one with no fix yet is reported. Findings set aside for now are listed, each with a reason and an expiry date, in
`.trivyignore.yaml` and `security/dependency-ignores.yaml`.

## Known advisories without a fix

The weekly scan reports these; each has a decision here and a date by which it is looked at again.

### meteorjson 3.13.0, in place of orjson 3.13.0 (decided 2026-12-24, review by 2027-03-22)

orjson is no longer installed. The libraries that used it (the LangGraph Postgres checkpointer and store, the
LangGraph SDK, and LangSmith through LangChain) now depend on meteorjson 3.13.0, a temporary fork of orjson 3.13.0
maintained by Trail of Bits, which commits to it until 2027-05-31. A guard test fails if orjson comes back.

These advisories are against orjson 3.13.0, and no orjson release fixes them. The advisory databases do not list
meteorjson, so the weekly audit reports nothing for it. That is not evidence that the fork is free of them:

| Advisory | Aliases | Severity | Affected function | In meteorjson 3.13.0 |
|---|---|---|---|---|
| PYSEC-2026-4406 | CVE-2026-120506, GHSA-x24x-6cph-g679 | Critical | `dumps` (nested arrays: out-of-bounds write) | Not stated as fixed |
| PYSEC-2026-4404 | CVE-2026-111186, GHSA-gxwc-9pfr-x84p | High | `dumps` (lists of strings then numbers) | Not stated as fixed |
| PYSEC-2026-4403 | CVE-2026-111182, GHSA-8w9h-qcf8-jg86 | High | `loads` (object-key cache collision) | Its changelog lists a matching fix, without naming the advisory |
| PYSEC-2026-4405 | CVE-2026-111189, GHSA-xx49-6mph-j9xm | — | `loads` on a `memoryview` | Not stated as fixed |

They are treated as present in meteorjson until its maintainers say otherwise.

The fork has advisories of its own, published in its repository and also without a fixed release:

| Advisory | Severity | Affected function |
|---|---|---|
| GHSA-qqhf-38q8-r27p | Medium | `dumps` of dynamically generated dataclasses retains their namespaces (CPython 3.12 and later) |
| GHSA-qrww-563p-hxwh | Medium | `dumps` of a datetime whose `tzinfo.utcoffset` raises can crash the process |
| GHSA-42ff-wvjr-wm4m | Medium | `dumps` of a NumPy datetime array with `OPT_SERIALIZE_NUMPY` can crash the process |

**Assessment: not reachable from casewarden, so kept, not ignored.** Every one of these advisories, orjson's and
the fork's own, is in `dumps` or `loads`. casewarden calls neither function, and neither do the code paths it uses:

- Requests are parsed by FastAPI with the standard library and Pydantic; responses are not `ORJSONResponse`.
- Checkpoints are serialised by LangGraph's `JsonPlusSerializer`, which uses ormsgpack, not meteorjson. psycopg's
  JSON handling uses the standard library.
- The MCP server is served through the same service, without meteorjson.
- LangSmith uses meteorjson only to send traces. Tracing is off: nothing configures it, and the agent image sets
  `LANGSMITH_TRACING=false`. The LangGraph SDK (a client for a hosted LangGraph server) and the LangGraph Postgres
  store are not used.

`tests/test_meteorjson_guard.py` pins this. It records every call of a meteorjson function, through its module and
any name another module bound from it (the libraries import it as `orjson`), and lets the real function run, so a
call a library swallows is recorded too. `test_no_flow_reaches_meteorjson` drives a complaint run from start to
approval, a pipeline and an agent question through the API, and both MCP tools, and finds the record empty. Its
positive control turns LangSmith tracing on, against a local endpoint that refuses connections: the same flows then
leave calls in the record, so the test can see the path it rules out. Turning tracing on, adopting the LangGraph store
or SDK, or using `ORJSONResponse` would make the advisories reachable: do none of these.

Look at this again by the review date, and before 2027-05-31 in any case, when the fork's support ends. The
advisory databases do not list meteorjson, so the weekly audit reports none of these: look at the fork's own
advisories (the Security tab of github.com/trailofbits/meteorjson) and at orjson's. A release
that states these advisories fixed, from meteorjson or from orjson once the libraries move back, ends this section.
Dependabot opens a security update for a fixed release at once (its cooldown applies to version updates only). Until
the release is a week old, uv's cooldown (`exclude-newer = "1 week"`) excludes it: let it in by name with
`exclude-newer-package = { <package> = false }` in `services/agent/pyproject.toml`, adding an entry for each release
the fix needs that is also newer than a week (a release of one package often needs new releases of its siblings),
relock, and remove the entries once those releases are a week old.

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
