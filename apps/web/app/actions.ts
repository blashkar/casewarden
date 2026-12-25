"use server";

import { cookies, headers } from "next/headers";
import { redirect } from "next/navigation";
import { agent, AgentError } from "@/lib/agent";
import { cookieSecure } from "@/lib/cookies";
import { demoUsers } from "@/lib/demo";
import { runPath, uuidOrThrow } from "@/lib/ids";
import { ASK_REFUSALS } from "@/lib/labels";
import { setting } from "@/lib/env";
import { currentSession, currentUser, SESSION_COOKIE } from "@/lib/session";
import { readSession, signSession } from "@/lib/tokens";
import type { Answer, QuestionView, RunView, SessionStarted } from "@/lib/types";

async function requireUser(): Promise<string> {
  const user = await currentUser();
  if (!user) redirect("/");
  return user;
}

/** Signs in: the agent service issues a new session id for this user (never one from the browser, so a session
 * cannot be fixed in advance), and the cookie refers to it. Any earlier session in this browser is ended first. */
export async function login(form: FormData): Promise<void> {
  const id = String(form.get("user") ?? "");
  if (!demoUsers().some((u) => u.id === id)) redirect("/");
  await endThisSession();
  const { session_id, expires_in } = await agent<SessionStarted>(id, "/sessions", { method: "POST" });
  const jar = await cookies();
  const ref = { userId: id, sessionId: session_id };
  jar.set(SESSION_COOKIE, await signSession(ref, setting("CW_WEB_SESSION_SECRET"), expires_in), {
    httpOnly: true,
    sameSite: "strict",
    secure: await secureCookie(),
    path: "/",
  });
  redirect("/");
}

async function secureCookie(): Promise<boolean> {
  const h = await headers();
  return cookieSecure({
    nodeEnv: process.env.NODE_ENV,
    insecureFlag: process.env.CW_INSECURE_COOKIE,
    forwardedProto: h.get("x-forwarded-proto"),
    origin: h.get("origin"),
  });
}

/** Ends this browser's session on the server, so a copy of the cookie stops working at once, then drops the cookie. */
async function endThisSession(): Promise<void> {
  const jar = await cookies();
  const ref = await readSession(jar.get(SESSION_COOKIE)?.value, setting("CW_WEB_SESSION_SECRET"));
  if (ref) await agent(ref.userId, "/sessions/end", { method: "POST", body: { session_id: ref.sessionId } });
  jar.delete(SESSION_COOKIE);
}

export async function logout(): Promise<void> {
  await endThisSession();
  redirect("/");
}

/** Ends every session of the signed-in user, in every browser. */
export async function logoutEverywhere(): Promise<void> {
  const session = await currentSession();
  if (session) await agent(session.userId, "/sessions/end-all", { method: "POST" });
  (await cookies()).delete(SESSION_COOKIE);
  redirect("/");
}

export type AskState = { view?: RunView; answer?: Answer | null; error?: string; note?: string };

const STILL_WORKING = "still_working";

export async function ask(_: AskState, form: FormData): Promise<AskState> {
  const user = await requireUser();
  try {
    const result = await agent<QuestionView>(user, "/questions", {
      method: "POST",
      body: {
        question: String(form.get("question") ?? ""),
        as_of: String(form.get("as_of") ?? ""),
        mode: form.get("mode") === "agent" ? "agent" : "pipeline",
      },
    });
    return { view: result, answer: result.answer };
  } catch (e) {
    const note = e instanceof AgentError && Object.hasOwn(ASK_REFUSALS, e.detail) ? ASK_REFUSALS[e.detail] : undefined;
    if (note) return { note };
    return { error: e instanceof AgentError ? e.detail : "the agent service is unavailable" };
  }
}

export async function startComplaint(form: FormData): Promise<void> {
  const user = await requireUser();
  const caseId = uuidOrThrow(form.get("case_id"));
  let run: RunView;
  try {
    run = await agent<RunView>(user, "/complaints", { method: "POST", body: { case_id: caseId } });
  } catch (e) {
    // Another reply was started meanwhile, or this one is still starting: the case page links to it.
    if (e instanceof AgentError && (e.detail === "run_open" || e.detail === STILL_WORKING)) {
      redirect(`/cases/${caseId}`);
    }
    if (e instanceof AgentError && e.detail === "at_capacity") redirect(`/cases/${caseId}?busy=1`);
    if (e instanceof AgentError && e.detail === "rate_limited") redirect(`/cases/${caseId}?limited=1`);
    if (e instanceof AgentError && e.detail === "pool_exhausted") redirect(`/cases/${caseId}?overloaded=1`);
    throw e;
  }
  redirect(`/runs/${uuidOrThrow(run.run_id)}`);
}

export async function confirmFacts(form: FormData): Promise<void> {
  const user = await requireUser();
  const runId = uuidOrThrow(form.get("run_id"));
  let note = "";
  try {
    await agent<RunView>(user, runPath(runId, "facts"), {
      method: "POST",
      body: { complaint_type: form.get("complaint_type"), event_date: form.get("event_date") },
    });
  } catch (e) {
    note = refusal(e);
  }
  redirect(`/runs/${runId}${note ? `?refused=${encodeURIComponent(note)}` : ""}`);
}

export async function decide(form: FormData): Promise<void> {
  const user = await requireUser();
  const runId = uuidOrThrow(form.get("run_id"));
  let note = "";
  try {
    await agent<RunView>(user, runPath(runId, "decision"), {
      method: "POST",
      body: { decision: form.get("decision") === "approve" ? "approve" : "reject" },
    });
  } catch (e) {
    note = refusal(e);
  }
  redirect(`/runs/${runId}${note ? `?refused=${encodeURIComponent(note)}` : ""}`);
}

export async function retryRun(form: FormData): Promise<void> {
  await moveRun(form, "retry");
}

export async function handRunToPerson(form: FormData): Promise<void> {
  await moveRun(form, "handoff");
}

async function moveRun(form: FormData, action: "retry" | "handoff"): Promise<void> {
  const user = await requireUser();
  const runId = uuidOrThrow(form.get("run_id"));
  let note = "";
  try {
    await agent<RunView>(user, runPath(runId, action), { method: "POST" });
  } catch (e) {
    note = refusal(e);
  }
  redirect(`/runs/${runId}${note ? `?refused=${encodeURIComponent(note)}` : ""}`);
}

/** What to tell the user about a failed action. A stopped run needs no note: its page says it stopped. */
function refusal(e: unknown): string {
  if (!(e instanceof AgentError)) return "error";
  return e.detail === "run_stopped" ? "" : e.detail;
}
