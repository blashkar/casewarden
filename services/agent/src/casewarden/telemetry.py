"""OpenTelemetry tracing. Content capture is off by design: spans carry names, ids, enums, counts, outcomes and
timings, never document, question, complaint, answer or letter text (tests/test_telemetry.py checks every
attribute of every span from every workflow).

Export: OTLP over HTTP when OTEL_EXPORTER_OTLP_ENDPOINT is set; the console when CW_TRACE_CONSOLE=1; otherwise
spans are created and dropped.
"""

from __future__ import annotations

import os
import time
from collections.abc import Awaitable, Callable
from functools import wraps
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter
from opentelemetry.trace import StatusCode

tracer = trace.get_tracer("casewarden")


def setup(service_name: str) -> TracerProvider:
    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    if os.environ.get("CW_TRACE_CONSOLE") == "1":
        provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))
    trace.set_tracer_provider(provider)
    return provider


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
    """One span per request with the route template (never the raw path or query) and the status code."""

    async def middleware(request: Any, call_next: Callable[[Any], Awaitable[Any]]) -> Any:
        start = time.monotonic()
        with tracer.start_as_current_span(
            "http.request", record_exception=False, set_status_on_exception=False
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
