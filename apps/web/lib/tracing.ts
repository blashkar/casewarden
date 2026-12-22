import "server-only";
import {
  context,
  propagation,
  trace,
  type Attributes,
  type Context,
  type TextMapGetter,
  type TextMapPropagator,
  type TextMapSetter,
} from "@opentelemetry/api";
import { AsyncLocalStorageContextManager } from "@opentelemetry/context-async-hooks";
import { W3CTraceContextPropagator, type ExportResult } from "@opentelemetry/core";
import { resourceFromAttributes } from "@opentelemetry/resources";
import {
  AlwaysOnSampler,
  BatchSpanProcessor,
  SimpleSpanProcessor,
  TracerProvider,
  type ReadableSpan,
  type SpanExporter,
  type SpanProcessor,
} from "@opentelemetry/sdk-trace";

/** Tracing on the web server (docs/adr/0012-trace-propagation.md). Every call to the agent service is a span, and
 * carries the W3C trace context so the service's request, the step it starts and its model calls are in the same
 * trace. Nothing is exported unless OTEL_EXPORTER_OTLP_ENDPOINT is set, as on the agent service; what is exported
 * is ids, route templates, methods, statuses and timings, never content. */

export const SCOPE = "casewarden-web";

/** Sends trace context to the agent service and never reads it from a request: the browser is outside the trust
 * boundary, so a trace starts here, whatever a browser claims. */
export class OutgoingTraceContext implements TextMapPropagator {
  private readonly w3c = new W3CTraceContextPropagator();
  inject(ctx: Context, carrier: unknown, setter: TextMapSetter): void {
    this.w3c.inject(ctx, carrier, setter);
  }
  extract(ctx: Context, _carrier: unknown, _getter: TextMapGetter): Context {
    return ctx;
  }
  fields(): string[] {
    return this.w3c.fields();
  }
}

const ID = /^(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|\d+)$/i;

/** A path with its ids replaced and no query: `/runs/{id}/facts`. */
export function pathTemplate(path: string): string {
  return path
    .split(/[?#]/, 1)
    .join("")
    .split("/")
    .map((segment) => (ID.test(segment) ? "{id}" : segment))
    .join("/");
}

/** A span name with no URL, query or id in it: the framework names some spans after the raw request URL. */
export function safeName(name: string): string {
  return name
    .split(/\s+/)
    .filter((word) => !word.includes("://"))
    .map((word) => (word.startsWith("/") ? pathTemplate(word) : word.split("?")[0]))
    .join(" ");
}

/** The framework's span attributes that carry no URL, query, header or text. */
const FRAMEWORK_ATTRIBUTES = new Set([
  "next.span_type",
  "next.route",
  "http.method",
  "http.status_code",
  "http.request.method",
  "http.response.status_code",
  "http.route",
]);

/** The span as exported. casewarden's own spans set only content-free attributes (tests/tracing.test.ts); a
 * framework span keeps the listed attributes and its timing, and loses events (exceptions carry messages) and its
 * status message. */
export function contentFree(span: ReadableSpan): ReadableSpan {
  const own = span.instrumentationScope.name === SCOPE;
  const attributes: Attributes = {};
  for (const [key, value] of Object.entries(span.attributes)) {
    if (own || FRAMEWORK_ATTRIBUTES.has(key)) attributes[key] = value;
  }
  return Object.create(span, {
    name: { value: own ? span.name : safeName(span.name) },
    attributes: { value: attributes },
    events: { value: [] },
    status: { value: { code: span.status.code } },
  }) as ReadableSpan;
}

/** Passes every span through `contentFree` on its way out. */
export class ContentFreeExporter implements SpanExporter {
  constructor(private readonly inner: SpanExporter) {}
  export(spans: ReadableSpan[], done: (result: ExportResult) => void): void {
    this.inner.export(spans.map(contentFree), done);
  }
  shutdown(): Promise<void> {
    return this.inner.shutdown();
  }
  forceFlush(): Promise<void> {
    return this.inner.forceFlush?.() ?? Promise.resolve();
  }
}

/** The OTLP endpoint, when an operator configured one: never a default, so nothing is sent unless asked. */
export function exportEndpoint(env: Record<string, string | undefined> = process.env): string | undefined {
  return env.OTEL_EXPORTER_OTLP_ENDPOINT?.trim() || undefined;
}

/** Registers the tracer provider, the outgoing-only propagator and the async context, once, at server start
 * (instrumentation.ts). `exporter` is for tests; otherwise OTLP over HTTP when an endpoint is configured, and no
 * export at all when not. Every span is recorded: there is no caller whose sampling decision is taken. */
export async function startTracing(exporter?: SpanExporter): Promise<TracerProvider> {
  const spanProcessors: SpanProcessor[] = [];
  if (exporter) {
    spanProcessors.push(new SimpleSpanProcessor({ exporter: new ContentFreeExporter(exporter) }));
  } else if (exportEndpoint()) {
    const { OTLPTraceExporter } = await import("@opentelemetry/exporter-trace-otlp-http");
    spanProcessors.push(new BatchSpanProcessor({ exporter: new ContentFreeExporter(new OTLPTraceExporter()) }));
  }
  const provider = new TracerProvider({
    resource: resourceFromAttributes({ "service.name": "casewarden-web" }),
    sampler: new AlwaysOnSampler(),
    spanProcessors,
  });
  context.setGlobalContextManager(new AsyncLocalStorageContextManager().enable());
  propagation.setGlobalPropagator(new OutgoingTraceContext());
  trace.setGlobalTracerProvider(provider);
  return provider;
}
