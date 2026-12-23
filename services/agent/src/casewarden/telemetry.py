"""OpenTelemetry tracing. Content capture is off by design: spans carry names, ids, enums, counts, outcomes and
timings, never document, question, complaint, answer or letter text (tests/test_telemetry.py checks every
attribute of every span from every workflow).

Export: OTLP over HTTP when OTEL_EXPORTER_OTLP_ENDPOINT is set; the console when CW_TRACE_CONSOLE=1; otherwise
spans are created and dropped.

A request joins its caller's trace through the W3C `traceparent` and `tracestate` headers (the web server sends
them; docs/adr/0012-trace-propagation.md). The headers are untrusted input: a malformed one is ignored, baggage is
never read, and the caller's sampled flag decides nothing, since every span is recorded.
"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from functools import wraps
from typing import Any

from opentelemetry import propagate, trace
from opentelemetry.context import Context
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    ConsoleSpanExporter,
    SpanExporter,
    SpanExportResult,
    SpanProcessor,
)
from opentelemetry.sdk.trace.sampling import ALWAYS_ON
from opentelemetry.trace import Link, SpanKind, Status, StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

tracer = trace.get_tracer("casewarden")
_W3C = TraceContextTextMapPropagator()  # traceparent and tracestate only: no baggage, which could carry anything


def provider(service_name: str) -> TracerProvider:
    """A tracer provider that records every span: a caller's sampled flag never decides whether a request, a step
    or a refusal is traced."""
    return TracerProvider(resource=Resource.create({"service.name": service_name}), sampler=ALWAYS_ON)


def caller_context(headers: Mapping[str, str]) -> Context | None:
    """The caller's trace from W3C `traceparent` and `tracestate`, or None to start a new trace. The headers are
    untrusted: anything malformed is ignored, never an error, and they only link spans; nothing else reads them."""
    try:
        context = _W3C.extract(headers)
    except Exception:  # a propagator must not fail a request, whatever it was sent
        return None
    return context if trace.get_current_span(context).get_span_context().is_valid else None


# ---- what leaves the process ---------------------------------------------------------------------------------------

# Libraries trace too: the MCP SDK, and any other that finds a tracer provider. Their spans can carry an exception's
# message (in an event or the status) or a value a client chose (a tool or method name). casewarden's own spans are
# content-free by construction (tests/test_telemetry.py); every other span leaves with an allowlist of attributes,
# values a client controls kept only when known, no events and no status message: the code stays, the text goes.
FOREIGN_ATTRIBUTES = frozenset(
    {
        "mcp.method.name",
        "mcp.protocol.version",
        "gen_ai.operation.name",
        "gen_ai.tool.name",
        "error.type",
        "rpc.response.status_code",
        "http.request.method",
        "http.response.status_code",
        "http.route",
    }
)
_CODE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]{0,63}|-?[0-9]{1,6}")  # a class name, an enum or a numeric code
OTHER = "other"


def _mcp_names() -> tuple[frozenset[str], frozenset[str]]:
    """The MCP methods and protocol versions the SDK knows: a client can name anything, so only these are kept."""
    from mcp.types import methods

    pairs = [*methods.CLIENT_REQUESTS, *methods.CLIENT_NOTIFICATIONS]
    return frozenset(m for m, _ in pairs), frozenset(v for _, v in pairs)


MCP_METHODS, MCP_VERSIONS = _mcp_names()
KNOWN_TOOLS: set[str] = set()  # filled by the MCP server with the tools it registers


def _known(key: str, value: Any) -> Any:
    known = {
        "mcp.method.name": MCP_METHODS,
        "mcp.protocol.version": MCP_VERSIONS,
        "gen_ai.tool.name": KNOWN_TOOLS,
        "gen_ai.prompt.name": frozenset(),
        "gen_ai.operation.name": frozenset({"execute_tool"}),
    }.get(key)
    if known is not None:
        return value if value in known else OTHER
    if isinstance(value, bool | int | float):
        return value
    return value if isinstance(value, str) and _CODE.fullmatch(value) else OTHER


def _allowed(attributes: Mapping[str, Any] | None) -> dict[str, Any]:
    return {k: _known(k, v) for k, v in (attributes or {}).items() if k in FOREIGN_ATTRIBUTES}


def _own(span: ReadableSpan) -> bool:
    scope = span.instrumentation_scope.name if span.instrumentation_scope else ""
    return scope == "casewarden" or scope.startswith("casewarden.")


def content_free(span: ReadableSpan) -> ReadableSpan:
    """The span as it may leave the process. casewarden's own spans are unchanged; another library's keep their
    identity, timing, links, kind and status code, the allowlisted attributes with safe values, and a name built
    from those values (an MCP span names its method and known tool, anything else its scope)."""
    if _own(span):
        return span
    attributes = _allowed(span.attributes)
    if "mcp.method.name" in attributes:
        name = " ".join(str(attributes[k]) for k in ("mcp.method.name", "gen_ai.tool.name") if k in attributes)
    else:
        name = span.instrumentation_scope.name if span.instrumentation_scope else OTHER
    return ReadableSpan(
        name=name,
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes=attributes,
        events=(),
        links=[Link(link.context, _allowed(link.attributes)) for link in span.links],
        kind=span.kind,
        status=Status(span.status.status_code),
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


class ContentFreeExporter(SpanExporter):
    """Passes every span through `content_free` on its way to `inner`."""

    def __init__(self, inner: SpanExporter):
        self.inner = inner

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return self.inner.export([content_free(s) for s in spans])

    def shutdown(self) -> None:
        self.inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self.inner.force_flush(timeout_millis)


def exporting(exporter: SpanExporter) -> SpanProcessor:
    """How every exporter is attached: batched, behind `ContentFreeExporter`."""
    return BatchSpanProcessor(ContentFreeExporter(exporter))


def use_w3c_propagation() -> None:
    """The process-wide propagator is W3C trace context only. Libraries that read or write trace context through
    the global propagator (the MCP SDK, from a request's `_meta`) then never read baggage."""
    propagate.set_global_textmap(_W3C)


def setup(service_name: str) -> TracerProvider:
    use_w3c_propagation()
    provider_ = provider(service_name)
    if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        provider_.add_span_processor(exporting(OTLPSpanExporter()))
    if os.environ.get("CW_TRACE_CONSOLE") == "1":
        provider_.add_span_processor(exporting(ConsoleSpanExporter()))
    trace.set_tracer_provider(provider_)
    return provider_


def traced_node(name: str, node_type: str, fn: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    """One span per node execution: workflow node name and type, attempt, outcome fields. No state text exists to
    leak (ADR-0003), and none is recorded."""

    @wraps(fn)
    def run(state: dict[str, Any], runtime: Any) -> dict[str, Any]:
        # Exceptions are not recorded as span events: their messages can carry text (a validation error echoes its
        # input). The status records the exception type only.
        with tracer.start_as_current_span(
            f"node.{name}", record_exception=False, set_status_on_exception=False
        ) as span:
            span.set_attribute("casewarden.node.type", node_type)
            span.set_attribute("casewarden.run_id", str(state.get("run_id", "")))
            try:
                out = fn(state, runtime)
            except Exception as e:
                span.set_status(StatusCode.ERROR, type(e).__name__)
                raise
            for key in ("attempt", "verify_result", "decision", "outcome"):
                if out.get(key) is not None:
                    span.set_attribute(f"casewarden.{key}", out[key])
            if "chunk_ids" in out:
                span.set_attribute("casewarden.chunks", len(out["chunk_ids"]))
            return out

    return run


def http_middleware() -> Callable[..., Awaitable[Any]]:
    """One span per request with the route template (never the raw path or query) and the status code, in the
    caller's trace when it sent one. A step the request starts in the background copies this context, so its node
    and model spans are in the same trace."""

    async def middleware(request: Any, call_next: Callable[[Any], Awaitable[Any]]) -> Any:
        start = time.monotonic()
        with tracer.start_as_current_span(
            "http.request",
            context=caller_context(request.headers),
            kind=SpanKind.SERVER,
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            try:
                response = await call_next(request)
            except Exception as e:
                span.set_status(StatusCode.ERROR, type(e).__name__)
                raise
            route = request.scope.get("route")
            span.set_attribute("http.request.method", request.method)
            span.set_attribute("http.route", getattr(route, "path", "unmatched"))
            span.set_attribute("http.response.status_code", response.status_code)
            span.set_attribute("casewarden.latency_ms", round((time.monotonic() - start) * 1000))
            if response.status_code >= 500:
                span.set_status(StatusCode.ERROR)
            return response

    return middleware
