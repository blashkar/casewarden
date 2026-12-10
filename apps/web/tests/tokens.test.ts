import { decodeJwt, decodeProtectedHeader, jwtVerify } from "jose";
import { describe, expect, it } from "vitest";
import { AGENT_AUDIENCE, mintAgentToken, readSession, signSession } from "../lib/tokens";

const SECRET = "web-test-secret-".padEnd(48, "x");
const OTHER = "another-secret-".padEnd(48, "y");

describe("agent tokens", () => {
  it("name the user, the agent audience and live 60 seconds", async () => {
    const t = await mintAgentToken("u-1", SECRET, 1_000_000_000_000);
    const claims = decodeJwt(t);
    expect(decodeProtectedHeader(t).alg).toBe("HS256");
    expect(claims.sub).toBe("u-1");
    expect(claims.aud).toBe(AGENT_AUDIENCE);
    expect((claims.exp ?? 0) - (claims.iat ?? 0)).toBe(60);
  });

  it("refuse short secrets", async () => {
    await expect(mintAgentToken("u-1", "short")).rejects.toThrow();
  });
});

describe("sessions", () => {
  it("round-trip", async () => {
    expect(await readSession(await signSession("u-2", SECRET), SECRET)).toBe("u-2");
  });

  it("reject another secret, garbage and nothing", async () => {
    expect(await readSession(await signSession("u-2", OTHER), SECRET)).toBeNull();
    expect(await readSession("not-a-token", SECRET)).toBeNull();
    expect(await readSession(undefined, SECRET)).toBeNull();
  });

  it("cannot be replayed as an agent token, nor an agent token as a session", async () => {
    const session = await signSession("u-3", SECRET);
    await expect(jwtVerify(session, new TextEncoder().encode(SECRET), { audience: AGENT_AUDIENCE })).rejects.toThrow();
    expect(await readSession(await mintAgentToken("u-3", SECRET), SECRET)).toBeNull();
  });

  it("expire", async () => {
    const old = await signSession("u-4", SECRET, Date.now() - 9 * 60 * 60 * 1000);
    expect(await readSession(old, SECRET)).toBeNull();
  });
});
