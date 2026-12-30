import { describe, expect, it } from "vitest";

import { buildSlices, MAX_SLICES, OTHER, OTHER_COLOR, percentLabel, segmentPath } from "@/lib/share-donut";

const items = (...values: number[]) => values.map((value, n) => ({ label: `m${n}`, value }));

describe("buildSlices", () => {
  it("orders by size, and the shares add up to the whole", () => {
    const slices = buildSlices(items(10, 50, 40));
    expect(slices.map((s) => s.label)).toEqual(["m1", "m2", "m0"]);
    expect(slices.reduce((sum, s) => sum + s.fraction, 0)).toBeCloseTo(1);
    expect(slices[0].fraction).toBeCloseTo(0.5);
  });

  it("lays the slices end to end round the circle", () => {
    const slices = buildSlices(items(1, 1, 2));
    expect(slices[0].start).toBe(0);
    for (let n = 1; n < slices.length; n++) expect(slices[n].start).toBeCloseTo(slices[n - 1].end);
    expect(slices.at(-1)!.end).toBeCloseTo(1);
  });

  it("leaves out items with nothing in them, and draws nothing when nothing is left", () => {
    expect(buildSlices(items(0, 5, -1)).map((s) => s.label)).toEqual(["m1"]);
    expect(buildSlices(items(0, 0))).toEqual([]);
    expect(buildSlices([])).toEqual([]);
  });

  it("folds a long tail into one grey Other", () => {
    const slices = buildSlices(items(100, 90, 80, 70, 60, 50, 40, 30));
    expect(slices).toHaveLength(MAX_SLICES + 1);
    const other = slices.at(-1)!;
    expect(other).toMatchObject({ label: OTHER, value: 50 + 40 + 30, color: OTHER_COLOR });
  });

  it("does not hide a single leftover behind Other: it keeps its own name", () => {
    const slices = buildSlices(items(60, 50, 40, 30, 20, 10));
    expect(slices).toHaveLength(MAX_SLICES + 1);
    expect(slices.map((s) => s.label)).not.toContain(OTHER);
  });

  it("gives every named slice its own colour", () => {
    const colours = buildSlices(items(5, 4, 3, 2, 1)).map((s) => s.color);
    expect(new Set(colours).size).toBe(5);
  });
});

describe("percentLabel", () => {
  it.each([[0.52, "52%"], [0.5, "50%"], [0.004, "<1%"], [1, "100%"], [0.334, "33%"]])("%s", (fraction, text) => expect(percentLabel(fraction)).toBe(text));
});

describe("segmentPath", () => {
  it("is one closed ring segment", () => {
    const path = segmentPath(90, 90, 84, 54, 0, 0.25);
    expect(path.startsWith("M")).toBe(true);
    expect(path.endsWith("Z")).toBe(true);
    expect(path.match(/A/g)).toHaveLength(2); // the outer edge and the inner edge
  });

  it("flags an arc longer than half the circle as large", () => {
    expect(segmentPath(90, 90, 84, 54, 0, 0.75)).toContain("0 1 1");
    expect(segmentPath(90, 90, 84, 54, 0, 0.25)).toContain("0 0 1");
  });

  it("draws a whole ring as two halves", () => {
    const path = segmentPath(90, 90, 84, 54, 0, 1);
    expect(path.match(/M/g)).toHaveLength(2);
  });

  it("starts at the top", () => {
    expect(segmentPath(90, 90, 84, 54, 0, 0.25).startsWith("M90.00,6.00")).toBe(true);
  });
});
