import { SignJWT, decodeJwt, decodeProtectedHeader, exportJWK, generateKeyPair, importJWK, jwtVerify } from "jose";
import { describe, expect, it } from "vitest";
import { AGENT_AUDIENCE, mintAgentToken, readSession, signSession, signingKey } from "../lib/tokens";

const SECRET = "web-test-secret-".padEnd(48, "x");
const OTHER = "another-secret-".padEnd(48, "y");

/** A key pair as `casewarden-agent-keys` makes one: the private JWK for the web server, the public for verifiers. */
async function testKeys() {
  const pair = await generateKeyPair("EdDSA", { crv: "Ed25519", extractable: true });
  const kid = "test-key";
  const privateJwk = { ...(await exportJWK(pair.privateKey)), kid };
  const publicJwk = { ...(await exportJWK(pair.publicKey)), kid };
  return { signing: await signingKey(JSON.stringify(privateJwk)), privateJwk, publicJwk };
}

describe("agent tokens", () => {
  it("are EdDSA with the key's id, name the user and the agent audience, and live 60 seconds", async () => {
    const { signing } = await testKeys();
    const t = await mintAgentToken("u-1", signing, 1_000_000_000_000);
    const claims = decodeJwt(t);
    expect(decodeProtectedHeader(t)).toEqual({ alg: "EdDSA", kid: "test-key" });
    expect(claims.sub).toBe("u-1");
    expect(claims.aud).toBe(AGENT_AUDIENCE);
    expect((claims.exp ?? 0) - (claims.iat ?? 0)).toBe(60);
  });

  it("verify with the public key alone, as the agent service does", async () => {
    const { signing, publicJwk } = await testKeys();
    const t = await mintAgentToken("u-1", signing);
    const verifier = await importJWK(publicJwk, "EdDSA");
    const { payload } = await jwtVerify(t, verifier, { audience: AGENT_AUDIENCE, algorithms: ["EdDSA"] });
    expect(payload.sub).toBe("u-1");
  });

  it("refuse a signing key that is not a private Ed25519 JWK with a key id", async () => {
    const { privateJwk, publicJwk } = await testKeys();
    await expect(signingKey(JSON.stringify(publicJwk))).rejects.toThrow("private Ed25519 JWK");
    await expect(signingKey(JSON.stringify({ ...privateJwk, kid: undefined }))).rejects.toThrow();
    await expect(signingKey(JSON.stringify({ kty: "oct", k: "c2VjcmV0", kid: "x" }))).rejects.toThrow();
    await expect(signingKey("not json")).rejects.toThrow();
  });
});

const HOURS_8 = 8 * 60 * 60;

describe("sessions", () => {
  it("round-trip", async () => {
    const ref = { userId: "u-2", sessionId: "s".repeat(43) };
    expect(await readSession(await signSession(ref, SECRET, HOURS_8), SECRET)).toEqual(ref);
  });

  it("reject another secret, garbage and nothing", async () => {
    expect(await readSession(await signSession({ userId: "u-2", sessionId: "s".repeat(43) }, OTHER, HOURS_8), SECRET)).toBeNull();
    expect(await readSession("not-a-token", SECRET)).toBeNull();
    expect(await readSession(undefined, SECRET)).toBeNull();
  });

  it("name a server-side session, or are not a session at all", async () => {
    const noSession = await new SignJWT({})
      .setProtectedHeader({ alg: "HS256" })
      .setSubject("u-5")
      .setAudience("casewarden-web")
      .setIssuedAt()
      .setExpirationTime("1h")
      .sign(new TextEncoder().encode(SECRET));
    expect(await readSession(noSession, SECRET)).toBeNull();
  });

  it("cannot be replayed as an agent token, nor an agent token as a session", async () => {
    const session = await signSession({ userId: "u-3", sessionId: "s".repeat(43) }, SECRET, HOURS_8);
    await expect(jwtVerify(session, new TextEncoder().encode(SECRET), { audience: AGENT_AUDIENCE })).rejects.toThrow();
    expect(await readSession(await mintAgentToken("u-3", (await testKeys()).signing), SECRET)).toBeNull();
  });

  it("expire after the lifetime the agent service reported, not a fixed one", async () => {
    const ref = { userId: "u-4", sessionId: "s".repeat(43) };
    const nineHoursAgo = Date.now() - 9 * 60 * 60 * 1000;
    expect(await readSession(await signSession(ref, SECRET, HOURS_8, nineHoursAgo), SECRET)).toBeNull();
    // CW_SESSION_HOURS=12: still valid after nine hours.
    expect(await readSession(await signSession(ref, SECRET, 12 * 60 * 60, nineHoursAgo), SECRET)).toEqual(ref);
    // CW_SESSION_HOURS=2: already expired after three.
    const threeHoursAgo = Date.now() - 3 * 60 * 60 * 1000;
    expect(await readSession(await signSession(ref, SECRET, 2 * 60 * 60, threeHoursAgo), SECRET)).toBeNull();
  });

  it("refuse a lifetime that is not positive whole seconds", async () => {
    const ref = { userId: "u-6", sessionId: "s".repeat(43) };
    for (const bad of [0, -1, 1.5, Number.NaN]) await expect(signSession(ref, SECRET, bad)).rejects.toThrow();
  });
});
