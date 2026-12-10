import { describe, expect, it } from "vitest";
import { COMPLAINT_TYPES, formatDate } from "../lib/labels";

describe("labels", () => {
  it("formats dates one way", () => {
    expect(formatDate("2026-09-20")).toBe("20 September 2026");
    expect(formatDate("2026-05-03T10:11:12+00:00")).toBe("3 May 2026");
    expect(formatDate(null)).toBe("");
  });

  it("names every complaint type", () => {
    expect(Object.keys(COMPLAINT_TYPES).sort()).toEqual(["account_fees", "card_disputes", "other", "transfer_scam"]);
  });
});
