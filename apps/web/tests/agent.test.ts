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
