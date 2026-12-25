import { SignJWT, importJWK, jwtVerify, type JWK } from "jose";

/** The agent service's audience and maximum lifetime: see services/agent/src/casewarden/api.py. */
export const AGENT_AUDIENCE = "agent";
export const AGENT_TTL_SECONDS = 60;
const SESSION_AUDIENCE = "casewarden-web";

const sessionKey = (secret: string) => {
  if (secret.length < 32) throw new Error("secrets must be at least 32 characters");
  return new TextEncoder().encode(secret);
};

/** The private Ed25519 key that signs agent tokens, as a JWK (docs/adr/0013): only the web server holds it; the
 * agent service and the MCP server verify with its public key. Imported once per distinct setting. */
export type SigningKey = { kid: string; key: CryptoKey };
const imported = new Map<string, Promise<SigningKey>>();

export function signingKey(jwkJson: string): Promise<SigningKey> {
  let key = imported.get(jwkJson);
  if (!key) {
    key = (async () => {
      const jwk = JSON.parse(jwkJson) as JWK;
      if (jwk.kty !== "OKP" || jwk.crv !== "Ed25519" || !jwk.d || !jwk.kid) {
        throw new Error("CW_AGENT_SIGNING_KEY must be a private Ed25519 JWK with a kid (casewarden-agent-keys)");
      }
      return { kid: jwk.kid, key: (await importJWK(jwk, "EdDSA")) as CryptoKey };
    })();
    imported.set(jwkJson, key);
  }
  return key;
}

/** A token for one call to the agent service, for the logged-in user only: EdDSA, with the key's id. */
export async function mintAgentToken(userId: string, signing: SigningKey, now = Date.now()): Promise<string> {
  const iat = Math.floor(now / 1000);
  return new SignJWT({})
    .setProtectedHeader({ alg: "EdDSA", kid: signing.kid })
    .setSubject(userId)
    .setAudience(AGENT_AUDIENCE)
    .setIssuedAt(iat)
    .setExpirationTime(iat + AGENT_TTL_SECONDS)
    .sign(signing.key);
}

/** The browser session cookie: a signed reference to a session kept on the server (docs/adr/0014), naming the user
 * and the session id the agent service issued at sign-in. The signature only stops tampering; whether the session
 * is still live (not logged out, idle or too old) is the server's answer, asked on every request. Its own secret
 * (HS256, held only by the web server), and a different audience and algorithm from agent tokens, so a session
 * cookie can never be replayed against the agent service. */
export type SessionRef = { userId: string; sessionId: string };

/** `expiresIn` is the session's lifetime as the agent service reports it when it starts the session
 * (CW_SESSION_HOURS), so the cookie lasts exactly as long as the session can. */
export async function signSession(
  ref: SessionRef,
  secret: string,
  expiresIn: number,
  now = Date.now(),
): Promise<string> {
  if (!Number.isInteger(expiresIn) || expiresIn <= 0) throw new Error("a session lifetime must be positive seconds");
  const iat = Math.floor(now / 1000);
  return new SignJWT({ sid: ref.sessionId })
    .setProtectedHeader({ alg: "HS256" })
    .setSubject(ref.userId)
    .setAudience(SESSION_AUDIENCE)
    .setIssuedAt(iat)
    .setExpirationTime(iat + expiresIn)
    .sign(sessionKey(secret));
}

export async function readSession(token: string | undefined, secret: string): Promise<SessionRef | null> {
  if (!token) return null;
  try {
    const { payload } = await jwtVerify(token, sessionKey(secret), {
      audience: SESSION_AUDIENCE,
      algorithms: ["HS256"],
    });
    const { sub, sid } = payload;
    return typeof sub === "string" && typeof sid === "string" ? { userId: sub, sessionId: sid } : null;
  } catch {
    return null;
  }
}
