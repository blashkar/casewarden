import { describe, expect, it, vi } from "vitest";

vi.mock("server-only", () => ({}));

describe("waiting for the agent service", () => {
  it("waits longer than a step may run, by the margin", async () => {
    const { agentTimeoutMs, MARGIN_SECONDS, STEP_BUDGET_SECONDS } = await import("../lib/agent");
    expect(MARGIN_SECONDS).toBeGreaterThan(0);
    for (const budget of [STEP_BUDGET_SECONDS, 30, 900]) {
      expect(agentTimeoutMs(budget)).toBe((budget + MARGIN_SECONDS) * 1000);
      expect(agentTimeoutMs(budget)).toBeGreaterThan(budget * 1000);
    }
  });
});

describe("error answers", () => {
  it("are reported by their code, and a validation error by one code", async () => {
    const { errorCode } = await import("../lib/agent");
    expect(errorCode(409, { detail: "run_busy" })).toBe("run_busy");
    expect(errorCode(409, { detail: "refused", rule: "the author may not approve their own draft" })).toBe(
      "the author may not approve their own draft",
    );
    expect(errorCode(422, { detail: [{ type: "value_error", loc: ["body", "question"], msg: "..." }] })).toBe(
      "invalid_input",
    );
    expect(errorCode(500, "not json")).toBe("error");
  });
});
