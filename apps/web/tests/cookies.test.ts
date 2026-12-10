import { describe, expect, it } from "vitest";
import { cookieSecure } from "../lib/cookies";

const prod = { nodeEnv: "production", insecureFlag: undefined, forwardedProto: null, origin: null };

describe("session cookie Secure flag", () => {
  it("is Secure in production with no headers at all", () => {
    expect(cookieSecure(prod)).toBe(true);
  });
  it("is insecure in production only with the explicit local flag", () => {
    expect(cookieSecure({ ...prod, insecureFlag: "1" })).toBe(false);
    expect(cookieSecure({ ...prod, insecureFlag: "true" })).toBe(true);
  });
  it("is Secure over https even with the flag", () => {
    expect(cookieSecure({ ...prod, insecureFlag: "1", forwardedProto: "https" })).toBe(true);
    expect(cookieSecure({ ...prod, insecureFlag: "1", origin: "https://bank.example" })).toBe(true);
    expect(cookieSecure({ ...prod, insecureFlag: "1", forwardedProto: "https, http" })).toBe(true);
  });
  it("follows the request in development", () => {
    expect(cookieSecure({ ...prod, nodeEnv: "development" })).toBe(false);
    expect(cookieSecure({ ...prod, nodeEnv: "development", forwardedProto: "https" })).toBe(true);
  });
});
