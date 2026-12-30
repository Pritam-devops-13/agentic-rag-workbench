import { describe, expect, it } from "vitest";

import { revealStep } from "./smooth-text";

const FRAME = 16;

function framesToShow(text: string): number {
  let shown = 0;
  let frames = 0;
  while (shown < text.length && frames < 10_000) {
    shown = revealStep(shown, text, FRAME);
    frames += 1;
  }
  return frames;
}

describe("revealStep", () => {
  it("shows everything once nothing is waiting, and says so for a text that shrank", () => {
    expect(revealStep(5, "hello", FRAME)).toBe(5);
    expect(revealStep(9, "hello", FRAME)).toBe(5);
  });

  it("always shows at least one more character", () => {
    expect(revealStep(0, "hello", FRAME)).toBeGreaterThanOrEqual(1);
    expect(revealStep(0, "hello", 0)).toBe(1);
    expect(revealStep(0, "hello", -5)).toBe(1);
  });

  it("never shows more than there is", () => {
    const text = "x".repeat(50);
    expect(revealStep(49, text, 10_000)).toBe(50);
    expect(revealStep(0, text, 10_000)).toBe(50);
  });

  it("shows a big backlog faster than a small one", () => {
    const big = revealStep(0, "x".repeat(2000), FRAME);
    const small = revealStep(0, "x".repeat(20), FRAME);
    expect(big).toBeGreaterThan(small);
  });

  it("clears even a whole long answer in about a second, never much longer", () => {
    // 2000 characters, 60 frames a second: the burst a slow thinking model sends after its wait.
    expect(framesToShow("x".repeat(2000))).toBeLessThan(90);
    expect(framesToShow("x".repeat(8000))).toBeLessThan(120);
  });

  it("types a short text out gently, one frame at a time, not all at once", () => {
    expect(framesToShow("Hello there")).toBeGreaterThan(3);
  });

  it("does not stop in the middle of an emoji", () => {
    const text = "ab😀cd"; // the emoji is two UTF-16 units, at 2 and 3
    expect(revealStep(2, text, FRAME)).toBe(4);
    const step = revealStep(1, text, 1);
    expect(step).toBe(2); // stopping before the pair is fine
  });
});
