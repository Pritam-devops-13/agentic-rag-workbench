import { describe, expect, it } from "vitest";

import { waitLabel } from "./wait-label";

describe("waitLabel", () => {
  it("says nothing while the wait is short", () => {
    for (const seconds of [0, 1, 3, 3.9]) expect(waitLabel(seconds)).toBeNull();
  });

  it("then says how long, in whole seconds, without claiming to know why", () => {
    expect(waitLabel(4)).toBe("Waiting for the model… 4 s");
    expect(waitLabel(17.8)).toBe("Waiting for the model… 17 s");
    expect(waitLabel(17)).not.toMatch(/think/i);
  });

  it("says nothing for a number that is not a time", () => {
    for (const seconds of [Number.NaN, Number.POSITIVE_INFINITY]) expect(waitLabel(seconds)).toBeNull();
  });
});
