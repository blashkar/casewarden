import { describe, expect, it } from "vitest";
import { pollSeconds } from "../lib/poll";

describe("following a run in the background", () => {
  it("polls quickly at first, then backs off to every 8 seconds", () => {
    expect([0, 1, 2, 3, 4, 5, 9].map(pollSeconds)).toEqual([1, 1, 2, 2, 4, 8, 8]);
    expect(pollSeconds(-1)).toBe(1);
  });
});
