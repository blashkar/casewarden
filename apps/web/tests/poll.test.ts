import { describe, expect, it } from "vitest";
import { pollSeconds } from "../lib/poll";

describe("following a run in the background", () => {
  it("backs off to every 8 seconds", () => {
    expect([0, 1, 2, 3, 4, 9].map(pollSeconds)).toEqual([1, 2, 4, 8, 8, 8]);
    expect(pollSeconds(-1)).toBe(1);
  });
});
