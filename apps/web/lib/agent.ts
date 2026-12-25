import "server-only";
import { context, propagation, SpanKind, SpanStatusCode, trace } from "@opentelemetry/api";
import { readFileSync } from "node:fs";
import { mintAgentToken, signingKey } from "./tokens";
import { setting } from "./env";
import { pathTemplate, SCOPE } from "./tracing";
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
 * refusal.
 *
 * Each call is a client span (method, path template, status; never the body, token or ids) and sends its trace
 * context, so the service's spans for the request and the step it starts join this trace. */
export async function agent<T>(userId: string, path: string, init?: { method?: string; body?: unknown }): Promise<T> {
  const method = init?.method ?? "GET";
  const template = pathTemplate(path);
  return trace.getTracer(SCOPE).startActiveSpan(
    `agent ${method} ${template}`,
    { kind: SpanKind.CLIENT, attributes: { "http.request.method": method, "url.template": template } },
    async (span) => {
      try {
        return await call<T>(userId, path, method, init?.body, (status) =>
          span.setAttribute("http.response.status_code", status),
        );
      } catch (e) {
        // A code, never the refusal's text: the two outcomes this client names itself, or the status.
        const own = e instanceof AgentError && (e.detail === "unavailable" || e.detail === "still_working");
        span.setAttribute("error.type", own ? e.detail : e instanceof AgentError ? String(e.status) : "error");
        span.setStatus({ code: SpanStatusCode.ERROR });
        throw e;
      } finally {
        span.end();
      }
    },
  );
}

/** The private signing key: CW_AGENT_SIGNING_KEY, or the file CW_AGENT_SIGNING_KEY_FILE names (a mounted secret). */
function signingKeySetting(): string {
  const file = process.env.CW_AGENT_SIGNING_KEY_FILE;
  return file ? readFileSync(file, "utf8") : setting("CW_AGENT_SIGNING_KEY");
}

async function call<T>(
  userId: string,
  path: string,
  method: string,
  payload: unknown,
  answered: (status: number) => void,
): Promise<T> {
  const token = await mintAgentToken(userId, await signingKey(signingKeySetting()));
  const headers: Record<string, string> = { Authorization: `Bearer ${token}`, "Content-Type": "application/json" };
  propagation.inject(context.active(), headers); // traceparent and tracestate, when tracing is on
  let res: Response;
  try {
    res = await fetch(`${setting("CW_AGENT_URL", "http://127.0.0.1:8100")}${path}`, {
      method,
      headers,
      body: payload === undefined ? undefined : JSON.stringify(payload),
      cache: "no-store",
      signal: AbortSignal.timeout(
        agentTimeoutMs(Number(setting("CW_STEP_BUDGET_SECONDS", String(STEP_BUDGET_SECONDS)))),
      ),
    });
  } catch (e) {
    if (e instanceof Error && e.name === "TimeoutError") throw new AgentError(504, "still_working");
    throw new AgentError(503, "unavailable");
  }
  answered(res.status);
  if (!res.ok) {
    throw new AgentError(res.status, errorCode(res.status, await res.json().catch(() => ({}))));
  }
  if (res.status === 204) return undefined as T; // no content: a check that passed, a session ended
  return (await res.json()) as T;
}

/** The code an error answer is reported by. Problem is every error body the service declares; a request validation
 * error (422) has a list in `detail` and is reported as `invalid_input`, since its messages are not for the page. */
export function errorCode(status: number, body: unknown): string {
  const b = (body ?? {}) as Partial<Problem> | { detail?: unknown; rule?: unknown };
  if (typeof b.rule === "string") return b.rule;
  if (typeof b.detail === "string") return b.detail;
  return status === 422 ? "invalid_input" : "error";
}
