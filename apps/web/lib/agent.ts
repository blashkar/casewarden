import "server-only";
import { mintAgentToken } from "./tokens";
import { setting } from "./env";

export class AgentError extends Error {
  constructor(
    public status: number,
    public detail: string,
  ) {
    super(`agent service ${status}: ${detail}`);
  }
}

/** Calls the agent service as `userId`, with a token minted for this one call. Runs on the server only. */
export async function agent<T>(userId: string, path: string, init?: { method?: string; body?: unknown }): Promise<T> {
  const token = await mintAgentToken(userId, setting("CW_TOKEN_SECRET"));
  let res: Response;
  try {
    res = await fetch(`${setting("CW_AGENT_URL", "http://127.0.0.1:8100")}${path}`, {
      method: init?.method ?? "GET",
      headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
      body: init?.body === undefined ? undefined : JSON.stringify(init.body),
      cache: "no-store",
      signal: AbortSignal.timeout(130_000),
    });
  } catch {
    throw new AgentError(503, "unavailable");
  }
  if (!res.ok) {
    const body = (await res.json().catch(() => ({}))) as { detail?: unknown; rule?: string };
    throw new AgentError(res.status, body.rule ?? (typeof body.detail === "string" ? body.detail : "error"));
  }
  return (await res.json()) as T;
}
