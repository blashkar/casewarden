import { describe, expect, it } from "vitest";
import { runPath, uuidOrThrow } from "../lib/ids";

const ID = "780889fe-27b2-4347-98ff-f2d842d3c584";

describe("ids in agent paths", () => {
  it("accepts a UUID", () => {
    expect(runPath(ID, "facts")).toBe(`/runs/${ID}/facts`);
  });

  it.each(["../questions", "x/../../cases", `${ID}/../../me`, "", "%2e%2e", ` ${ID}`, null, 42])(
    "refuses %j",
    (bad) => {
      expect(() => uuidOrThrow(bad)).toThrow("invalid id");
      expect(() => runPath(bad, "decision")).toThrow("invalid id");
    },
  );
});
