import { SignJWT, jwtVerify } from "jose";

/** The agent service's audience and maximum lifetime: see services/agent/src/casewarden/api.py. */
export const AGENT_AUDIENCE = "agent";
export const AGENT_TTL_SECONDS = 60;
const SESSION_AUDIENCE = "casewarden-web";
const SESSION_TTL_SECONDS = 8 * 60 * 60;

const key = (secret: string) => {
  if (secret.length < 32) throw new Error("secrets must be at least 32 characters");
  return new TextEncoder().encode(secret);
};

/** A token for one call to the agent service, for the logged-in user only. */
export async function mintAgentToken(userId: string, secret: string, now = Date.now()): Promise<string> {
  const iat = Math.floor(now / 1000);
  return new SignJWT({})
    .setProtectedHeader({ alg: "HS256" })
    .setSubject(userId)
    .setAudience(AGENT_AUDIENCE)
    .setIssuedAt(iat)
    .setExpirationTime(iat + AGENT_TTL_SECONDS)
    .sign(key(secret));
}

/** The browser session: which demo user is logged in. A different secret and audience from agent tokens, so a
 * session cookie can never be replayed against the agent service. */
export async function signSession(userId: string, secret: string, now = Date.now()): Promise<string> {
  const iat = Math.floor(now / 1000);
  return new SignJWT({})
    .setProtectedHeader({ alg: "HS256" })
    .setSubject(userId)
    .setAudience(SESSION_AUDIENCE)
    .setIssuedAt(iat)
    .setExpirationTime(iat + SESSION_TTL_SECONDS)
    .sign(key(secret));
}

export async function readSession(token: string | undefined, secret: string): Promise<string | null> {
  if (!token) return null;
  try {
    const { payload } = await jwtVerify(token, key(secret), { audience: SESSION_AUDIENCE, algorithms: ["HS256"] });
    return typeof payload.sub === "string" ? payload.sub : null;
  } catch {
    return null;
  }
}
