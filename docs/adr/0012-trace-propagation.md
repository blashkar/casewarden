# ADR-0012: One trace from the web server to the model call

## Context

A person's action in the browser becomes a server action on the web server, a request to the agent service, a step
that the service runs on a worker thread after answering, and the nodes and model calls of that step. Each was
traced on its own: the service's request span started a new trace, and the web server made none. Following one slow
or failed action meant matching timestamps across services. The traces must still never hold content, and the
headers that link them come from another process.

## Decision

- **W3C Trace Context.** Every call from the web server to the agent service is a client span and sends
  `traceparent` (and `tracestate`). The service's request span continues that trace, and a step it starts in the
  background copies the request's context, so its node and model spans are in the same trace: web server action,
  API request, step, nodes, model calls.
- **Incoming headers are untrusted.** The service reads `traceparent` and `tracestate` only, through the
  W3C propagator: baggage, which could carry anything, is never read. A malformed header starts a new trace and is
  never an error. Nothing but span parenting reads the headers: not authorisation, which comes from the token, and
  not sampling, since the service records every span whatever the caller's sampled flag says.
- **The browser is outside.** The web server's propagator injects and never extracts, so a browser cannot choose
  the trace its requests join; a trace starts on the web server.
- **One request span on the service.** FastAPI's own telemetry is off: it would record raw paths and queries, read
  baggage and record exception messages. The request span is casewarden's, with the route template.
- **Content stays off on the web server too.** casewarden's web spans hold the method, the path template (ids
  replaced) and the status, or a code on failure: never the body, the token, ids or a refusal's text. The framework
  (Next.js) adds spans of its own once a tracer provider exists; they are exported with their timing, a short list
  of attributes (route template, method, status, span type) and a name with any URL, query or id removed, and
  without events or status messages.
- **Libraries' spans leave content-free on the agent service too.** The MCP SDK traces every request itself,
  and other libraries trace once a provider exists. Their spans can carry an exception's message (in an event or
  the status) or a value a client chose (a tool or method name). Every exporter on the agent service sits behind
  `ContentFreeExporter`: casewarden's own spans pass unchanged, and any other scope keeps its ids, timing, links,
  kind and status code, an allowlist of attributes (method, tool, protocol version, operation, error type, response
  code, HTTP method and route), with the values a client controls kept only when known (the SDK's MCP methods and
  versions, the tools the server registers) and anything else replaced by `other`; events and the status
  description are dropped. The MCP SDK's middleware stays: what it records is reduced on the way out.
- **One propagator per process.** The agent service sets W3C trace context as the process-wide propagator, so
  a library that extracts through it (the MCP SDK, from a request's `_meta`) links to a caller's trace and never
  reads baggage.
- **Nothing leaves unless configured.** As on the agent service, spans are created and dropped unless
  `OTEL_EXPORTER_OTLP_ENDPOINT` is set, and then go only to that OTLP endpoint: an operator's own collector. No
  hosted service is involved, and LangSmith tracing stays off (SECURITY.md relies on it).

## Consequences

- One trace id finds everything one action caused, across both processes and the worker thread.
- The web server registers an OpenTelemetry provider at start (`instrumentation.ts`); with no endpoint it costs a
  span per call and sends nothing.
- The MCP server's request spans come from the MCP SDK; an MCP client links them to its trace through `_meta`,
  read with the same W3C-only propagator.
- Tests: the service joins a caller's trace for the request, the background step's nodes and the model calls, with
  the sampled flag set or not; malformed headers are ignored; baggage never reaches a span; a request has exactly one
  span; an MCP tool's failure message and a client-chosen tool name never reach an exported span, while a raw
  exporter beside it shows they were there; any library's exception event and status message are dropped; the MCP
  SDK's extraction yields no baggage (`tests/test_telemetry.py`). The web server sends `traceparent` that continues
  the action's trace with its call as parent, exports no body, token, id or refusal text, ignores a browser's
  `traceparent`, and strips URLs, queries, events and messages from framework spans
  (`apps/web/tests/tracing.test.ts`). In the browser suite, the stack exports to a local OTLP sink, and starting a
  complaint yields one trace holding the web server's call, the API request as its child and the background step's
  nodes and model call, with no complaint text, name, token or cookie (`apps/web/e2e/tracing.spec.ts`).
