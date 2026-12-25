import { describe, expect, it } from "vitest";
import { ASK_REFUSALS, COMPLAINT_TYPES, formatDate, OVERLOADED } from "../lib/labels";

describe("labels", () => {
  it("formats dates one way", () => {
    expect(formatDate("2026-09-20")).toBe("20 September 2026");
    expect(formatDate("2026-05-03T10:11:12+00:00")).toBe("3 May 2026");
    expect(formatDate(null)).toBe("");
  });

  it("names every complaint type", () => {
    expect(Object.keys(COMPLAINT_TYPES).sort()).toEqual(["account_fees", "card_disputes", "other", "transfer_scam"]);
  });

  it("words every refusal a question can wait out", () => {
    expect(Object.keys(ASK_REFUSALS).sort()).toEqual([
      "at_capacity",
      "invalid_input",
      "own_questions_under_way",
      "pool_exhausted",
      "rate_limited",
      "still_working",
    ]);
    expect(ASK_REFUSALS.at_capacity).toMatch(/not recorded/);
    expect(ASK_REFUSALS.own_questions_under_way).toMatch(/not recorded/);
    expect(ASK_REFUSALS.invalid_input).toMatch(/3 to 2000 characters/);
    // An earlier write of the request may have been committed: never claimed to be unchanged.
    expect(ASK_REFUSALS.pool_exhausted).toBe(OVERLOADED);
    expect(OVERLOADED).not.toMatch(/not recorded|nothing (was )?changed/i);
  });
});
