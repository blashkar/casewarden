import "server-only";
import { cookies } from "next/headers";
import { readSession } from "./tokens";
import { setting } from "./env";

export const SESSION_COOKIE = "cw_session";

export async function currentUser(): Promise<string | null> {
  const jar = await cookies();
  return readSession(jar.get(SESSION_COOKIE)?.value, setting("CW_WEB_SESSION_SECRET"));
}
