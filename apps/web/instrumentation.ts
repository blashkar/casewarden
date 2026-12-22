/** Runs once when the server starts: tracing on the Node.js runtime (lib/tracing.ts). Nothing is exported unless
 * OTEL_EXPORTER_OTLP_ENDPOINT is set. */
export async function register(): Promise<void> {
  if (process.env.NEXT_RUNTIME === "nodejs") {
    const { startTracing } = await import("./lib/tracing");
    await startTracing();
  }
}
