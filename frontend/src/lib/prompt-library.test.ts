import { afterEach, describe, expect, it, vi } from "vitest";

import {
  DEFAULT_PREFS,
  PREFS_KEY,
  filterByChip,
  matchPrompts,
  promptChips,
  promptTint,
  readPrefs,
  sortPrompts,
  versionLine,
  visibleVariables,
  writePrefs
} from "@/lib/prompt-library";
import type { PromptSummary } from "@/lib/types";

const item = (over: Partial<PromptSummary>): PromptSummary => ({ name: "summary", description: "Summaries", version: 1, label: "v1", variables: ["text"], source: "organization", ...over });

afterEach(() => { window.localStorage.clear(); vi.restoreAllMocks(); });

describe("promptChips", () => {
  it("counts all, platform and the organization's own, and leaves out an empty group", () => {
    expect(promptChips([item({}), item({ name: "qa", source: "platform" }), item({ name: "x" })])).toEqual([
      { key: "all", label: "All", count: 3 },
      { key: "platform", label: "Platform", count: 1 },
      { key: "organization", label: "Your organization", count: 2 }
    ]);
    expect(promptChips([item({})]).map((chip) => chip.key)).toEqual(["all", "organization"]);
    expect(promptChips([])).toEqual([{ key: "all", label: "All", count: 0 }]);
  });

  it("filters by the chip", () => {
    const list = [item({}), item({ name: "qa", source: "platform" })];
    expect(filterByChip(list, "all")).toHaveLength(2);
    expect(filterByChip(list, "platform").map((entry) => entry.name)).toEqual(["qa"]);
    expect(filterByChip(list, "organization").map((entry) => entry.name)).toEqual(["summary"]);
  });
});

describe("matchPrompts", () => {
  const list = [item({}), item({ name: "qa", description: "Plain Q&A", variables: ["question"] })];
  it("matches the name, the description and a variable name, ignoring case", () => {
    expect(matchPrompts(list, "SUMM").map((entry) => entry.name)).toEqual(["summary"]);
    expect(matchPrompts(list, "q&a").map((entry) => entry.name)).toEqual(["qa"]);
    expect(matchPrompts(list, "Question").map((entry) => entry.name)).toEqual(["qa"]);
    expect(matchPrompts(list, "  ")).toBe(list);
    expect(matchPrompts(list, "zzz")).toEqual([]);
  });
});

describe("sortPrompts", () => {
  const a = item({ name: "alpha", variables: ["a", "b", "c"], updated_at: null });
  const b = item({ name: "bravo", variables: ["a"], updated_at: "2026-10-01T00:00:00Z" });
  const c = item({ name: "charlie", variables: ["a", "b"], updated_at: "2026-10-20T00:00:00Z" });
  const d = item({ name: "delta", variables: ["a"], updated_at: "not a date" });

  it("sorts by name", () => expect(sortPrompts([c, a, b], "name").map((entry) => entry.name)).toEqual(["alpha", "bravo", "charlie"]));
  it("sorts the newest first, with unknown or unreadable times last and by name among themselves", () => {
    expect(sortPrompts([a, d, b, c], "updated").map((entry) => entry.name)).toEqual(["charlie", "bravo", "alpha", "delta"]);
  });
  it("sorts the most variables first, then by name", () => expect(sortPrompts([b, d, c, a], "variables").map((entry) => entry.name)).toEqual(["alpha", "charlie", "bravo", "delta"]));
  it("does not change the list it was given", () => {
    const list = [c, a, b];
    sortPrompts(list, "name");
    expect(list).toEqual([c, a, b]);
  });
});

describe("visibleVariables, versionLine and promptTint", () => {
  it("shows the first four variables and counts the rest", () => {
    expect(visibleVariables(["a", "b", "c", "d", "e", "f"])).toEqual({ shown: ["a", "b", "c", "d"], more: 2 });
    expect(visibleVariables(["a"])).toEqual({ shown: ["a"], more: 0 });
  });

  it("puts the update time after the version, and only the version when there is no time", () => {
    const now = new Date("2026-10-30T12:00:00Z");
    expect(versionLine({ label: "v3", updated_at: "2026-10-28T12:00:00Z" }, now)).toBe("v3 · updated 2 days ago");
    expect(versionLine({ label: "v3", updated_at: "2026-10-29T08:00:00Z" }, now)).toBe("v3 · updated yesterday");
    expect(versionLine({ label: "v3", updated_at: "2026-10-30T11:00:00Z" }, now)).toBe("v3 · updated 1 hour ago");
    expect(versionLine({ label: "v3", updated_at: null }, now)).toBe("v3");
    expect(versionLine({ label: "v3" }, now)).toBe("v3");
    expect(versionLine({ label: "v3", updated_at: "junk" }, now)).toBe("v3");
  });

  it("gives the same tint to the same name, within range", () => {
    expect(promptTint("summary")).toBe(promptTint("summary"));
    for (const name of ["a", "qa", "classify", "rewrite"]) {
      expect(promptTint(name)).toBeGreaterThanOrEqual(0);
      expect(promptTint(name)).toBeLessThan(6);
    }
  });
});

describe("remembered choices", () => {
  it("returns the defaults when nothing is saved, and what was saved after a write", () => {
    expect(readPrefs()).toEqual(DEFAULT_PREFS);
    writePrefs({ layout: "list", sort: "updated", chip: "platform" });
    expect(readPrefs()).toEqual({ layout: "list", sort: "updated", chip: "platform" });
  });

  it("falls back to the defaults for what is invalid, per field", () => {
    window.localStorage.setItem(PREFS_KEY, JSON.stringify({ layout: "tiles", sort: "variables", chip: "" }));
    expect(readPrefs()).toEqual({ ...DEFAULT_PREFS, sort: "variables" });
    window.localStorage.setItem(PREFS_KEY, "not json");
    expect(readPrefs()).toEqual(DEFAULT_PREFS);
  });

  it("does not fail when the browser refuses to read or write", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("blocked"); });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("blocked"); });
    expect(readPrefs()).toEqual(DEFAULT_PREFS);
    expect(() => writePrefs(DEFAULT_PREFS)).not.toThrow();
  });
});
