import { describe, expect, it } from "vitest";

import { answerStats } from "./answer-stats";

describe("answerStats", () => {
  it("joins what is known: model, tokens, seconds, cached", () => {
    expect(answerStats({ model: "local", total_tokens: 120, latency_s: 1.4, cached: true })).toBe("local · 120 tokens · 1.4s · cached");
  });

  it("rounds the time to two decimals and drops a trailing zero", () => {
    expect(answerStats({ model: "m", total_tokens: 1, latency_s: 2 })).toBe("m · 1 tokens · 2s");
    expect(answerStats({ model: "m", total_tokens: 1, latency_s: 0.12345 })).toBe("m · 1 tokens · 0.12s");
  });

  it("leaves out each part that is missing", () => {
    expect(answerStats({ total_tokens: 5 })).toBe("5 tokens");
    expect(answerStats({ model: "m", latency_s: 3 })).toBe("m · 3s");
  });

  it("is null when nothing is known, so no empty line is drawn", () => {
    expect(answerStats({})).toBeNull();
    expect(answerStats(null)).toBeNull();
    expect(answerStats({ cached: true })).toBeNull();
    expect(answerStats({ model: "", total_tokens: "12", latency_s: Number.NaN })).toBeNull();
  });
});
