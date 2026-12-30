import { describe, expect, it } from "vitest";

import {
  activePreset, clampCut, defaultCut, defaultSearch, describeCut, isOptions, maxOverlap, minMatchHint, minMatchLabel, overlapAdvice, overlapPercent,
  parseCut, parseSearch, passageTokens, problemWith, searchFields, searchSummary, setAsideNote, splitChipLabel, splitLabel, splittingFields, SPLIT_PRESETS
} from "@/lib/retrieval-settings";
import type { RetrievalOptions } from "@/lib/types";

const OPTIONS: RetrievalOptions = {
  chunk_size_default: 1200, chunk_size_min: 200, chunk_size_max: 4000, chunk_overlap_default: 150, max_overlap_share: 0.25,
  recommended_overlap_min: 0.1, recommended_overlap_max: 0.2, chars_per_token: 4, top_k_default: 5, top_k_max: 20
};

describe("the limits the server states", () => {
  it("is recognised only when every figure is a number", () => {
    expect(isOptions(OPTIONS)).toBe(true);
    expect(isOptions(undefined)).toBe(false);
    expect(isOptions(null)).toBe(false);
    expect(isOptions({ ...OPTIONS, top_k_max: "20" })).toBe(false);
    expect(isOptions({ ...OPTIONS, chunk_size_min: Number.NaN })).toBe(false);
    expect(isOptions(Object.fromEntries(Object.entries(OPTIONS).filter(([key]) => key !== "chars_per_token")))).toBe(false);
  });
});

describe("the rule between passage length and overlap", () => {
  it("allows at most a quarter of the length, rounded down", () => {
    expect([200, 1200, 1001, 4000].map((size) => maxOverlap(size, OPTIONS))).toEqual([50, 300, 250, 1000]);
  });

  it("says what the server would refuse, in the server's words", () => {
    expect(problemWith({ size: 1200, overlap: 150 }, OPTIONS)).toBeNull();
    expect(problemWith({ size: 1200, overlap: 300 }, OPTIONS)).toBeNull();
    expect(problemWith({ size: 1200, overlap: 301 }, OPTIONS)).toBe("Overlap can be at most 25% of the passage length: 300 characters for passages of 1,200.");
    expect(problemWith({ size: 199, overlap: 0 }, OPTIONS)).toBe("Passage length must be between 200 and 4,000 characters.");
    expect(problemWith({ size: 4001, overlap: 0 }, OPTIONS)).toBe("Passage length must be between 200 and 4,000 characters.");
    expect(problemWith({ size: 1000, overlap: -1 }, OPTIONS)).toBe("Overlap cannot be negative.");
    expect(problemWith({ size: 1000.5, overlap: 0 }, OPTIONS)).toBe("Passage length and overlap must be whole numbers.");
  });

  it("puts any cut on the sliders' steps and inside the rule, so a slider can never offer a refused pair", () => {
    expect(clampCut({ size: 1210, overlap: 150 }, OPTIONS)).toEqual({ size: 1200, overlap: 150 });
    expect(clampCut({ size: 50, overlap: 0 }, OPTIONS)).toEqual({ size: 200, overlap: 0 });
    expect(clampCut({ size: 9000, overlap: 0 }, OPTIONS)).toEqual({ size: 4000, overlap: 0 });
    // A shorter passage lowers the ceiling, so the overlap is cut back with it.
    expect(clampCut({ size: 400, overlap: 150 }, OPTIONS)).toEqual({ size: 400, overlap: 100 });
    expect(clampCut({ size: 1250, overlap: 9999 }, OPTIONS)).toEqual({ size: 1250, overlap: 310 }); // the ceiling is 312, the nearest step below it is 310
    expect(clampCut({ size: 1200, overlap: -40 }, OPTIONS)).toEqual({ size: 1200, overlap: 0 });
  });

  it.each([200, 250, 400, 1000, 1200, 1250, 1999, 2400, 4000])("never gives an overlap over the ceiling at length %i", (size) => {
    for (const overlap of [0, 5, 49, 50, 99, 150, 301, 312, 999, 5000]) {
      const cut = clampCut({ size, overlap }, OPTIONS);
      expect(problemWith(cut, OPTIONS)).toBeNull();
      expect(cut.overlap).toBeLessThanOrEqual(maxOverlap(cut.size, OPTIONS));
    }
  });
});

describe("the quick settings", () => {
  it("are all inside the rule", () => {
    for (const preset of SPLIT_PRESETS) expect(problemWith(clampCut(preset.cut, OPTIONS), OPTIONS)).toBeNull();
  });

  it("name the standard for nothing chosen, and for a choice equal to the server's default", () => {
    expect(activePreset(null, OPTIONS)).toBe("standard");
    expect(activePreset(defaultCut(OPTIONS), OPTIONS)).toBe("standard");
    expect(splitChipLabel(null, OPTIONS)).toBe("Standard");
  });

  it("are recognised, and anything else is custom, with its numbers on the chip", () => {
    expect(activePreset({ size: 600, overlap: 90 }, OPTIONS)).toBe("short");
    expect(splitChipLabel({ size: 600, overlap: 90 }, OPTIONS)).toBe("Shorter passages");
    expect(activePreset({ size: 2400, overlap: 300 }, OPTIONS)).toBe("long");
    expect(activePreset({ size: 800, overlap: 100 }, OPTIONS)).toBe("custom");
    expect(splitChipLabel({ size: 800, overlap: 100 }, OPTIONS)).toBe("Custom · 800 / 100");
  });
});

describe("what a cut means, in words", () => {
  it("gives the length in characters, tokens and words, and the overlap as a share", () => {
    expect(describeCut({ size: 1200, overlap: 150 }, OPTIONS)).toBe("Passages of about 1,200 characters (about 300 tokens, 230 words), with 150 characters (12.5%) repeated at each boundary.");
    expect(describeCut({ size: 1000, overlap: 0 }, OPTIONS)).toBe("Passages of about 1,000 characters (about 250 tokens, 190 words), with no overlap.");
  });

  it("works out the share of the passage", () => {
    expect(overlapPercent({ size: 1200, overlap: 150 })).toBe(12.5);
    expect(overlapPercent({ size: 1000, overlap: 250 })).toBe(25);
  });

  it("advises only outside the usual 10 to 20 percent, and never forbids", () => {
    expect(overlapAdvice({ size: 1000, overlap: 100 }, OPTIONS)).toBeNull();
    expect(overlapAdvice({ size: 1000, overlap: 200 }, OPTIONS)).toBeNull();
    expect(overlapAdvice({ size: 1000, overlap: 250 }, OPTIONS)).toMatch(/Above 20%, passages mostly repeat each other.*10 to 20% is the usual range/);
    expect(overlapAdvice({ size: 1000, overlap: 50 }, OPTIONS)).toMatch(/Below 10%/);
    expect(overlapAdvice({ size: 1000, overlap: 0 }, OPTIONS)).toMatch(/With no overlap/);
  });
});

describe("what an upload carries", () => {
  it("is nothing for the standard, so the server's own splitting applies and a re-upload stays unchanged", () => {
    expect(splittingFields(null, OPTIONS)).toEqual({});
    expect(splittingFields(defaultCut(OPTIONS), OPTIONS)).toEqual({});
    expect(splittingFields({ size: 600, overlap: 90 }, null)).toEqual({});
  });

  it("is both fields for any other choice (the server refuses one alone)", () => {
    expect(splittingFields({ size: 600, overlap: 90 }, OPTIONS)).toEqual({ chunk_size: 600, chunk_overlap: 90 });
    expect(splittingFields({ size: 600, overlap: 0 }, OPTIONS)).toEqual({ chunk_size: 600, chunk_overlap: 0 });
  });
});

describe("a remembered splitting", () => {
  it("comes back as it was chosen", () => {
    expect(parseCut(JSON.stringify({ size: 600, overlap: 90 }), OPTIONS)).toEqual({ size: 600, overlap: 90 });
  });

  it("is forgotten when it is the standard, absent, unreadable, or something the server would now refuse", () => {
    expect(parseCut(null, OPTIONS)).toBeNull();
    expect(parseCut("not json", OPTIONS)).toBeNull();
    expect(parseCut(JSON.stringify({ size: 1200, overlap: 150 }), OPTIONS)).toBeNull();
    expect(parseCut(JSON.stringify({ size: 100, overlap: 0 }), OPTIONS)).toBeNull();
    expect(parseCut(JSON.stringify({ size: 1000, overlap: 600 }), OPTIONS)).toBeNull();
    expect(parseCut(JSON.stringify({ size: "600", overlap: 90 }), OPTIONS)).toBeNull();
    expect(parseCut(JSON.stringify({ size: 600 }), OPTIONS)).toBeNull();
  });

  it("is put on a step, so a slider can show it", () => {
    expect(parseCut(JSON.stringify({ size: 610, overlap: 93 }), OPTIONS)).toEqual({ size: 600, overlap: 90 });
  });
});

describe("how a question searches", () => {
  it("sends nothing at the defaults", () => {
    expect(searchFields(null, OPTIONS)).toEqual({});
    expect(searchFields(defaultSearch(OPTIONS), OPTIONS)).toEqual({});
    expect(searchFields({ topK: 8, minMatch: 40 }, null)).toEqual({});
  });

  it("sends only what was changed, with the minimum as the 0 to 1 the server takes", () => {
    expect(searchFields({ topK: 8, minMatch: 0 }, OPTIONS)).toEqual({ top_k: 8 });
    expect(searchFields({ topK: 5, minMatch: 40 }, OPTIONS)).toEqual({ min_score: 0.4 });
    expect(searchFields({ topK: 3, minMatch: 65 }, OPTIONS)).toEqual({ top_k: 3, min_score: 0.65 });
  });

  it("summarises the choice for the chip", () => {
    expect(searchSummary(null, OPTIONS)).toBe("5 passages");
    expect(searchSummary({ topK: 1, minMatch: 0 }, OPTIONS)).toBe("1 passage");
    expect(searchSummary({ topK: 8, minMatch: 40 }, OPTIONS)).toBe("8 passages · at least 40%");
  });

  it("estimates the most tokens of passages a question sends", () => {
    expect(passageTokens(5, OPTIONS)).toBe(1500);
    expect(passageTokens(20, OPTIONS)).toBe(6000);
  });

  it("explains the minimum honestly, including that it counts words and not meaning", () => {
    expect(minMatchLabel(0)).toBe("Off");
    expect(minMatchLabel(40)).toBe("40%");
    expect(minMatchHint(0)).toMatch(/Off: the best passages found are used/);
    expect(minMatchHint(40)).toMatch(/fewer than 40% of your question's words.*saves their tokens.*no answer is written.*words, not meaning/);
  });

  it("restores a remembered choice inside the limits, and forgets the default or nonsense", () => {
    expect(parseSearch(JSON.stringify({ topK: 8, minMatch: 40 }), OPTIONS)).toEqual({ topK: 8, minMatch: 40 });
    expect(parseSearch(JSON.stringify({ topK: 99, minMatch: 400 }), OPTIONS)).toEqual({ topK: 20, minMatch: 100 });
    expect(parseSearch(JSON.stringify({ topK: 0, minMatch: -5 }), OPTIONS)).toEqual({ topK: 1, minMatch: 0 });
    expect(parseSearch(JSON.stringify({ topK: 5, minMatch: 0 }), OPTIONS)).toBeNull();
    expect(parseSearch(JSON.stringify({ topK: "8", minMatch: 40 }), OPTIONS)).toBeNull();
    expect(parseSearch("nope", OPTIONS)).toBeNull();
    expect(parseSearch(null, OPTIONS)).toBeNull();
  });
});

describe("what a version says about its cut", () => {
  it("names the passage length and overlap, and says when it was not recorded", () => {
    expect(splitLabel(1200, 150)).toBe("Split in 1,200-character passages, 150 overlap");
    expect(splitLabel(600, 0)).toBe("Split in 600-character passages, 0 overlap");
    expect(splitLabel(null, null)).toBe("Splitting not recorded");
    expect(splitLabel(undefined, undefined)).toBe("Splitting not recorded");
  });
});

describe("the note when a minimum left passages out", () => {
  it("counts them, in the singular and the plural", () => {
    expect(setAsideNote(1)).toBe("1 passage below your minimum match was left out.");
    expect(setAsideNote(2)).toBe("2 passages below your minimum match were left out.");
  });

  it("says nothing for none, or for what is not a count", () => {
    for (const value of [0, null, undefined, -1, 1.5, "2", Number.NaN]) expect(setAsideNote(value)).toBeNull();
  });
});
