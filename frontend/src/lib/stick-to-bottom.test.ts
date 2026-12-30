import { describe, expect, it } from "vitest";

import { isNearBottom } from "./stick-to-bottom";

describe("isNearBottom", () => {
  it("is true at the very bottom and when the list does not scroll at all", () => {
    expect(isNearBottom({ scrollTop: 600, clientHeight: 400, scrollHeight: 1000 })).toBe(true);
    expect(isNearBottom({ scrollTop: 0, clientHeight: 400, scrollHeight: 300 })).toBe(true);
  });

  it("is true within the slack, so a small nudge up does not stop the following", () => {
    expect(isNearBottom({ scrollTop: 530, clientHeight: 400, scrollHeight: 1000 })).toBe(true);
    expect(isNearBottom({ scrollTop: 520, clientHeight: 400, scrollHeight: 1000 })).toBe(true);
  });

  it("is false once the person has scrolled up to read", () => {
    expect(isNearBottom({ scrollTop: 300, clientHeight: 400, scrollHeight: 1000 })).toBe(false);
    expect(isNearBottom({ scrollTop: 519, clientHeight: 400, scrollHeight: 1000 })).toBe(false);
  });

  it("takes the slack as an argument", () => {
    expect(isNearBottom({ scrollTop: 519, clientHeight: 400, scrollHeight: 1000 }, 200)).toBe(true);
    expect(isNearBottom({ scrollTop: 590, clientHeight: 400, scrollHeight: 1000 }, 0)).toBe(false);
  });
});
