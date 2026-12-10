import { describe, expect, it } from "vitest";
import { forDisplay } from "../lib/display";

describe("display text", () => {
  it("drops leak-test markers and keeps everything else", () => {
    const text = "Record marker fallow-delta-4078.\n\nMaria called on 2026-09-20.";
    expect(forDisplay(text)).toBe("Maria called on 2026-09-20.");
    expect(forDisplay("This version is in force. Record marker amber-anchor-1234. More.")).toBe(
      "This version is in force. More.",
    );
  });

  it("leaves ordinary text alone", () => {
    expect(forDisplay("Record keeping matters.")).toBe("Record keeping matters.");
  });
});
