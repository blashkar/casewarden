import "server-only";
import { cache } from "react";
import { cookies } from "next/headers";
import { agent, AgentError } from "./agent";
import { readSession, type SessionRef } from "./tokens";
import { setting } from "./env";

export const SESSION_COOKIE = "cw_session";

/** The signed-in session, or null. The cookie's signature is checked here, and the agent service then says whether
 * the session is still live (docs/adr/0014): logging out anywhere, being idle too long or reaching the session's
 * lifetime ends it at once, whatever the cookie says. Asked once per request. An unreachable service is an error,
 * not a sign-out. */
export const currentSession = cache(async (): Promise<SessionRef | null> => {
  const jar = await cookies();
  const ref = await readSession(jar.get(SESSION_COOKIE)?.value, setting("CW_WEB_SESSION_SECRET"));
  if (!ref) return null;
  try {
    await agent(ref.userId, "/sessions/check", { method: "POST", body: { session_id: ref.sessionId } });
  } catch (e) {
    if (e instanceof AgentError && (e.status === 401 || e.status === 422)) return null;
    throw e;
  }
  return ref;
});

export async function currentUser(): Promise<string | null> {
  return (await currentSession())?.userId ?? null;
}
