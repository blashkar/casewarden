import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { context, propagation, ROOT_CONTEXT, SpanStatusCode, trace } from "@opentelemetry/api";
import { InMemorySpanExporter } from "@opentelemetry/sdk-trace";
import { exportJWK, generateKeyPair } from "jose";

vi.mock("server-only", () => ({}));

const RUN = "2f1c6a0e-8b0e-4c9a-9d55-3b0f1f7c2a11";
const SECRET_BODY = "my card was used at a shop I have never visited";
const exported = new InMemorySpanExporter();

beforeAll(async () => {
  const pair = await generateKeyPair("EdDSA", { crv: "Ed25519", extractable: true });
  process.env.CW_AGENT_SIGNING_KEY = JSON.stringify({ ...(await exportJWK(pair.privateKey)), kid: "tracing-test" });
  process.env.CW_AGENT_URL = "http://agent.test";
  const { startTracing } = await import("../lib/tracing");
  await startTracing(exported);
});

afterEach(() => {
  exported.reset();
  vi.unstubAllGlobals();
});

/** Records what the web server sends to the agent service and answers 200. */
function stubAgent(status = 200) {
  const sent: { url: string; headers: Record<string, string> }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: { headers: Record<string, string> }) => {
      sent.push({ url, headers: init.headers });
      return new Response(JSON.stringify({ ok: true, detail: "a refusal's words" }), { status });
    }),
  );
  return sent;
}

const TRACEPARENT = /^00-([0-9a-f]{32})-([0-9a-f]{16})-01$/;

describe("trace context to the agent service", () => {
  it("continues the request's trace, with the call's own span as the service's parent", async () => {
    const { agent } = await import("../lib/agent");
    const sent = stubAgent();
    // Stands in for the framework's span around a server action.
    const action = trace.getTracer("next.js").startSpan("executing server action");
    await context.with(trace.setSpan(context.active(), action), () =>
      agent("user-1", `/runs/${RUN}/facts`, { method: "POST", body: { complaint: SECRET_BODY } }),
    );
    action.end();

    const header = sent[0]?.headers.traceparent ?? "";
    const [, traceId, parentId] = TRACEPARENT.exec(header) ?? [];
    expect(traceId).toBe(action.spanContext().traceId);
    const call = exported.getFinishedSpans().find((s) => s.name.startsWith("agent "));
    expect(call?.spanContext().spanId).toBe(parentId);
    expect(call?.parentSpanContext?.spanId).toBe(action.spanContext().spanId);
    expect(call?.name).toBe("agent POST /runs/{id}/facts");
    expect(call?.attributes).toEqual({
      "http.request.method": "POST",
      "url.template": "/runs/{id}/facts",
      "http.response.status_code": 200,
    });
  });

  it("exports no body, token, id or refusal text", async () => {
    const { agent } = await import("../lib/agent");
    const sent = stubAgent(409);
    await expect(
      agent("user-1", `/runs/${RUN}/decision`, { method: "POST", body: { note: SECRET_BODY } }),
    ).rejects.toThrow();
    const everything = JSON.stringify(
      exported.getFinishedSpans().map((s) => ({ n: s.name, a: s.attributes, e: s.events, st: s.status })),
    );
    const token = (sent[0]?.headers.Authorization ?? "").replace("Bearer ", "");
    expect(token.length).toBeGreaterThan(20);
    for (const text of [SECRET_BODY, token, "Bearer", RUN, "a refusal's words", "user-1"]) {
      expect(everything).not.toContain(text);
    }
    const call = exported.getFinishedSpans().find((s) => s.name.startsWith("agent "));
    expect(call?.attributes["error.type"]).toBe("409");
    expect(call?.status.code).toBe(SpanStatusCode.ERROR);
  });

  it("names an unreachable service by its own code", async () => {
    const { agent } = await import("../lib/agent");
    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new TypeError("connect ECONNREFUSED 10.0.0.1"))));
    await expect(agent("user-1", "/me")).rejects.toThrow();
    const call = exported.getFinishedSpans().find((s) => s.name.startsWith("agent "));
    expect(call?.attributes["error.type"]).toBe("unavailable");
    expect(JSON.stringify(call?.attributes)).not.toContain("ECONNREFUSED");
  });

  it("never takes a trace from a browser's request", () => {
    const carrier = { traceparent: "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01" };
    const extracted = propagation.extract(ROOT_CONTEXT, carrier);
    expect(trace.getSpanContext(extracted)).toBeUndefined();
  });
});

describe("what leaves the web server", () => {
  it("keeps a framework span's timing and safe attributes, not its URL, query, events or messages", async () => {
    const span = trace.getTracer("next.js").startSpan(`GET /runs/${RUN}?refused=the+author+may+not`, {
      attributes: {
        "http.target": `/runs/${RUN}?refused=the+author+may+not`,
        "http.url": `http://agent.test/runs/${RUN}`,
        "next.route": "/runs/[runId]",
        "http.method": "GET",
        "http.status_code": 200,
      },
    });
    span.addEvent("exception", { "exception.message": SECRET_BODY });
    span.setStatus({ code: SpanStatusCode.ERROR, message: SECRET_BODY });
    span.end();
    const [out] = exported.getFinishedSpans();
    expect(out?.name).toBe("GET /runs/{id}");
    expect(out?.attributes).toEqual({ "next.route": "/runs/[runId]", "http.method": "GET", "http.status_code": 200 });
    expect(out?.events).toEqual([]);
    expect(out?.status).toEqual({ code: SpanStatusCode.ERROR });
    expect(out?.spanContext().traceId).toBe(span.spanContext().traceId);
  });

  it("strips URLs from framework span names", async () => {
    const { safeName } = await import("../lib/tracing");
    expect(safeName(`fetch POST http://api:8100/runs/${RUN}/facts`)).toBe("fetch POST");
    expect(safeName("render route (app) /runs/[runId]")).toBe("render route (app) /runs/[runId]");
    expect(safeName("GET /cases?q=private")).toBe("GET /cases");
  });

  it("exports nothing unless an endpoint is configured", async () => {
    const { exportEndpoint } = await import("../lib/tracing");
    expect(exportEndpoint({})).toBeUndefined();
    expect(exportEndpoint({ OTEL_EXPORTER_OTLP_ENDPOINT: "  " })).toBeUndefined();
    expect(exportEndpoint({ OTEL_EXPORTER_OTLP_ENDPOINT: "http://collector:4318" })).toBe("http://collector:4318");
  });
});
