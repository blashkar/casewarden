import { describe, expect, it } from "vitest";
import { contentSecurityPolicy } from "../lib/csp";

describe("content security policy", () => {
  const csp = contentSecurityPolicy("abc123");
  it.each([
    "default-src 'self'",
    "script-src 'self' 'nonce-abc123' 'strict-dynamic'",
    "object-src 'none'",
    "base-uri 'none'",
    "frame-ancestors 'none'",
  ])("contains %s", (directive) => {
    expect(csp).toContain(directive);
  });

  it("never allows inline scripts or eval in production", () => {
    const script = csp.split("; ").find((d) => d.startsWith("script-src")) ?? "";
    expect(script).not.toContain("unsafe-inline");
    expect(script).not.toContain("unsafe-eval");
  });
});
