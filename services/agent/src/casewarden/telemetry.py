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
import time
from collections.abc import Awaitable, Callable, Mapping
from functools import wraps
from typing import Any

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_ON
from opentelemetry.trace import SpanKind, StatusCode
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


def setup(service_name: str) -> TracerProvider:
    provider_ = provider(service_name)
    if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        provider_.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    if os.environ.get("CW_TRACE_CONSOLE") == "1":
        provider_.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))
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
