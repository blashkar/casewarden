import { expect, test } from "@playwright/test";
import { CASES, closeOpenRuns, openCase, signIn } from "./helpers";

/** The API, the MCP server and the web server export to the e2e profile's OTLP sink (compose.yaml). */
const SINK = process.env.CW_OTLP_SINK ?? "http://otlp-sink:4318";

type Span = {
  service: string;
  name: string;
  trace_id: string;
  span_id: string;
  parent_span_id: string;
  attributes: Record<string, unknown>;
  events: string[];
};

async function spans(): Promise<Span[]> {
  const res = await fetch(`${SINK}/spans`);
  expect(res.ok).toBe(true);
  return (await res.json()) as Span[];
}

test("one trace spans the web server's call, the API request and the step it starts in the background", async ({
  page,
}) => {
  await signIn(page, "Sam Okafor");
  await closeOpenRuns(CASES.maria);
  await openCase(page, CASES.maria);
  await page.getByRole("button", { name: "Draft a reply" }).click();
  await expect(page.getByTestId("run-status")).toHaveText("Waiting for the officer to confirm the facts");
  const runId = new URL(page.url()).pathname.split("/").pop() ?? "";
  expect(runId).toMatch(/^[0-9a-f-]{36}$/);

  // Both services batch their exports for a few seconds, and a span is exported when it ends: the server action's
  // span ends after the call it makes. So the poll waits until every span the test relies on has arrived.
  const STEP_SPANS = ["node.classify", "node.confirm_facts", "model.extract_facts"];
  let trace: Span[] = [];
  const complete = (t: Span[]) => {
    const call = t.find((s) => s.service === "casewarden-web" && s.name === "agent POST /complaints");
    const request = t.find((s) => s.service === "casewarden-api" && s.attributes["http.route"] === "/complaints");
    const steps = new Set(t.filter((s) => s.service === "casewarden-api").map((s) => s.name));
    return {
      // The web server's call is the API request's parent, and the call itself sits under the server action's span.
      call: Boolean(call),
      requestUnderCall: Boolean(call && request && request.parent_span_id === call.span_id),
      callUnderAction: Boolean(
        call && t.some((s) => s.service === "casewarden-web" && s.span_id === call.parent_span_id),
      ),
      // The step ran on a worker thread after the request answered, and is still in the same trace.
      steps: STEP_SPANS.every((name) => steps.has(name)),
    };
  };
  await expect
    .poll(
      async () => {
        const all = await spans();
        const step = all.find((s) => s.name === "node.confirm_facts" && s.attributes["casewarden.run_id"] === runId);
        trace = step ? all.filter((s) => s.trace_id === step.trace_id) : [];
        return complete(trace);
      },
      { timeout: 30_000, intervals: [1_000] },
    )
    .toEqual({ call: true, requestUnderCall: true, callUnderAction: true, steps: true });

  // Ids, codes, statuses and counts only: no complaint text, user name, token or cookie.
  const everything = JSON.stringify(trace);
  for (const text of ["I sent $2,400", "Maria Chen", "Sam Okafor", "Bearer", "eyJ", "cw_session"]) {
    expect(everything).not.toContain(text);
  }
});
