"""A minimal OTLP/HTTP trace receiver for the browser suite: the API, the MCP server and the web server export to
it (compose's e2e profile), and a test reads back what they sent. Test-only; it is not in any image.

POST /v1/traces accepts protobuf (the agent service's exporter) or JSON (the web server's). GET /spans returns every
span received, flattened: service, scope, name, trace and span ids (hex), parent id, attributes. GET /health
answers 200.
"""

from __future__ import annotations

import argparse
import base64
import gzip
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue

SPANS: list[dict[str, Any]] = []
LOCK = threading.Lock()
MAX_BODY = 8 * 1024 * 1024


def _value(v: AnyValue) -> Any:
    kind = v.WhichOneof("value")
    return getattr(v, kind) if kind in ("string_value", "bool_value", "int_value", "double_value") else str(v)


def from_protobuf(body: bytes) -> list[dict[str, Any]]:
    request = ExportTraceServiceRequest()
    request.ParseFromString(body)
    out = []
    for rs in request.resource_spans:
        service = next((_value(a.value) for a in rs.resource.attributes if a.key == "service.name"), "")
        for ss in rs.scope_spans:
            for s in ss.spans:
                out.append(
                    {
                        "service": service,
                        "scope": ss.scope.name,
                        "name": s.name,
                        "trace_id": s.trace_id.hex(),
                        "span_id": s.span_id.hex(),
                        "parent_span_id": s.parent_span_id.hex(),
                        "attributes": {a.key: _value(a.value) for a in s.attributes},
                        "events": [e.name for e in s.events],
                    }
                )
    return out


def _json_id(value: str, size: int) -> str:
    """OTLP/JSON ids are hex; accept base64 as some exporters send it."""
    if not value:
        return ""
    if len(value) == size * 2:
        return value.lower()
    return base64.b64decode(value).hex()


def _json_value(v: dict[str, Any]) -> Any:
    for key in ("stringValue", "boolValue", "doubleValue"):
        if key in v:
            return v[key]
    if "intValue" in v:
        return int(v["intValue"])
    return json.dumps(v)


def from_json(body: bytes) -> list[dict[str, Any]]:
    out = []
    for rs in json.loads(body).get("resourceSpans", []):
        attrs = rs.get("resource", {}).get("attributes", [])
        service = next((_json_value(a["value"]) for a in attrs if a["key"] == "service.name"), "")
        for ss in rs.get("scopeSpans", []):
            for s in ss.get("spans", []):
                out.append(
                    {
                        "service": service,
                        "scope": ss.get("scope", {}).get("name", ""),
                        "name": s["name"],
                        "trace_id": _json_id(s["traceId"], 16),
                        "span_id": _json_id(s["spanId"], 8),
                        "parent_span_id": _json_id(s.get("parentSpanId", ""), 8),
                        "attributes": {a["key"]: _json_value(a["value"]) for a in s.get("attributes", [])},
                        "events": [e.get("name", "") for e in s.get("events", [])],
                    }
                )
    return out


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: bytes = b"", kind: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            self._send(200, b"{}")
        elif self.path == "/spans":
            with LOCK:
                self._send(200, json.dumps(SPANS).encode())
        else:
            self._send(404)

    def _body(self) -> bytes | None:
        """The request body, sent with a length or chunked (as Node's exporter streams it), gunzipped if need be."""
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            body = b""
            while True:
                size = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                if size == 0:
                    self.rfile.readline()
                    break
                body += self.rfile.read(size)
                self.rfile.readline()
                if len(body) > MAX_BODY:
                    return None
        else:
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 < length <= MAX_BODY:
                return None
            body = self.rfile.read(length)
        return gzip.decompress(body) if self.headers.get("Content-Encoding") == "gzip" else body

    def do_POST(self) -> None:  # noqa: N802
        body = self._body() if self.path == "/v1/traces" else None
        if not body:
            self._send(400)
            return
        kind = self.headers.get("Content-Type", "")
        spans = from_json(body) if "json" in kind else from_protobuf(body)
        with LOCK:
            SPANS.extend(spans)
        if "json" in kind:
            self._send(200, b"{}")
        else:
            self._send(200, b"", "application/x-protobuf")

    def log_message(self, *_args: Any) -> None:
        pass


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=4318)
    args = parser.parse_args()
    ThreadingHTTPServer(("0.0.0.0", args.port), Handler).serve_forever()  # noqa: S104 (inside the compose network)


if __name__ == "__main__":
    main()
