import "server-only";
import { mintAgentToken } from "./tokens";
import { setting } from "./env";
import type { Problem } from "./types";

export class AgentError extends Error {
  constructor(
    public status: number,
    public detail: string,
  ) {
    super(`agent service ${status}: ${detail}`);
  }
}

/** How long one request may spend running a step of a run, in seconds: the agent service starts no model call that
 * could end later (docs/adr/0009-time-budgets.md). Read from CW_STEP_BUDGET_SECONDS, as the service reads it;
 * the default matches the service's, and services/agent/tests/test_guards.py fails if they drift. */
export const STEP_BUDGET_SECONDS = 300;
/** Retrieval, the database and the network, on top of the model calls the step budget bounds. */
export const MARGIN_SECONDS = 60;

/** How long to wait for the agent service: the step budget plus the margin, so a step that is still within its
 * budget is never abandoned. */
export function agentTimeoutMs(stepBudgetSeconds: number): number {
  return (stepBudgetSeconds + MARGIN_SECONDS) * 1000;
}

/** Calls the agent service as `userId`, with a token minted for this one call. Runs on the server only. If the
 * wait runs out, the step may still be running on the service: that is reported as `still_working`, never as a
 * refusal. */
export async function agent<T>(userId: string, path: string, init?: { method?: string; body?: unknown }): Promise<T> {
  const token = await mintAgentToken(userId, setting("CW_TOKEN_SECRET"));
  let res: Response;
  try {
    res = await fetch(`${setting("CW_AGENT_URL", "http://127.0.0.1:8100")}${path}`, {
      method: init?.method ?? "GET",
      headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
      body: init?.body === undefined ? undefined : JSON.stringify(init.body),
      cache: "no-store",
      signal: AbortSignal.timeout(
        agentTimeoutMs(Number(setting("CW_STEP_BUDGET_SECONDS", String(STEP_BUDGET_SECONDS)))),
      ),
    });
  } catch (e) {
    if (e instanceof Error && e.name === "TimeoutError") throw new AgentError(504, "still_working");
    throw new AgentError(503, "unavailable");
  }
  if (!res.ok) {
    // Problem is every error body the service declares; a request validation error has a list in `detail`.
    const body = (await res.json().catch(() => ({}))) as Partial<Problem> | { detail?: unknown; rule?: undefined };
    throw new AgentError(res.status, body.rule ?? (typeof body.detail === "string" ? body.detail : "error"));
  }
  return (await res.json()) as T;
}
