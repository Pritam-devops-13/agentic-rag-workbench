import { afterEach, describe, expect, it, vi } from "vitest";

import {
  ALL_CHIP,
  DEFAULT_PREFS,
  PREFS_KEY,
  STARS_KEY,
  TINT_COUNT,
  agentChips,
  agentIcon,
  agentTags,
  agentTint,
  chipKeyOf,
  filterByChip,
  filterByStatus,
  matchAgents,
  readPrefs,
  readStars,
  sortAgents,
  updatedLabel,
  visibleTags,
  writePrefs,
  writeStars
} from "@/lib/agent-library";
import type { RegistryAgent } from "@/lib/types";

const agent = (over: Partial<RegistryAgent>): RegistryAgent => ({ name: "billing", description: "Answers questions about billing", version: 1, handoff_mode: "none", handoffs: [], tools: [], model: null, source: "organization", model_id: null, ...over });
const SPACES = [{ id: "p1", name: "Finance" }, { id: "p2", name: "Legal" }];

afterEach(() => { vi.restoreAllMocks(); window.localStorage.clear(); });

describe("agentChips", () => {
  it("is All, then the platform's agents, then each workspace by name, then agents with no workspace, with counts", () => {
    const list = [agent({ name: "loose" }), agent({ name: "contracts", project_id: "p2" }), agent({ name: "ledger", project_id: "p1" }), agent({ name: "ledger-2", project_id: "p1" }), agent({ name: "general", source: "platform" })];
    expect(agentChips(list, SPACES)).toEqual([
      { key: "all", label: "All", count: 5 },
      { key: "platform", label: "Platform", count: 1 },
      { key: "workspace:p1", label: "Finance", count: 2 },
      { key: "workspace:p2", label: "Legal", count: 1 },
      { key: "organization", label: "Organization-wide", count: 1 }
    ]);
  });

  it("has no chip for a place with no agents", () => {
    expect(agentChips([agent({ name: "a", project_id: "p1" })], SPACES).map((chip) => chip.label)).toEqual(["All", "Finance"]);
    expect(agentChips([])).toEqual([{ key: "all", label: "All", count: 0 }]);
  });

  it("names a workspace from the agent when the caller's list does not have it, and says 'A workspace' otherwise", () => {
    const chips = agentChips([agent({ name: "a", project_id: "px", project_name: "Support" }), agent({ name: "b", project_id: "py" })]);
    expect(chips.slice(1).map((chip) => chip.label)).toEqual(["A workspace", "Support"]);
  });
});

describe("filterByChip", () => {
  const list = [agent({ name: "loose" }), agent({ name: "ledger", project_id: "p1" }), agent({ name: "general", source: "platform" })];
  it("keeps the agents filed under the chip, and everything for All", () => {
    expect(filterByChip(list, ALL_CHIP)).toHaveLength(3);
    expect(filterByChip(list, "platform").map((item) => item.name)).toEqual(["general"]);
    expect(filterByChip(list, "workspace:p1").map((item) => item.name)).toEqual(["ledger"]);
    expect(filterByChip(list, "organization").map((item) => item.name)).toEqual(["loose"]);
    expect(chipKeyOf(list[1])).toBe("workspace:p1");
  });
});

describe("tags, icons and tints", () => {
  it("tags a platform agent first, then its tools in plain words, then its model", () => {
    expect(agentTags(agent({ source: "platform", tools: ["calculator", "web_search"], model: "gpt4o" }))).toEqual(["Platform", "Calculator", "Web search", "gpt4o"]);
    expect(agentTags(agent({ tools: [] }))).toEqual([]);
  });

  it("shows at most three tags and counts the rest", () => {
    expect(visibleTags(["a", "b", "c", "d", "e"])).toEqual({ shown: ["a", "b", "c"], more: 2 });
    expect(visibleTags(["a"])).toEqual({ shown: ["a"], more: 0 });
  });

  it("picks the icon of the first tool that has one, and a bot when none does", () => {
    expect(agentIcon(agent({ tools: ["other", "date", "calculator"] }))).toBe("date");
    expect(agentIcon(agent({ tools: ["lookup"] }))).toBe("lookup");
    expect(agentIcon(agent({ tools: ["calculator"] }))).toBe("calculator");
    expect(agentIcon(agent({ tools: [] }))).toBe("bot");
  });

  it("gives the same name the same tint every time, always one of the palette", () => {
    expect(agentTint("ledger")).toBe(agentTint("ledger"));
    for (const name of ["a", "ledger", "contracts", "general-assistant", "x".repeat(50)]) {
      expect(agentTint(name)).toBeGreaterThanOrEqual(0);
      expect(agentTint(name)).toBeLessThan(TINT_COUNT);
    }
    expect(new Set(["a", "b", "c", "d", "e", "f", "g", "h"].map(agentTint)).size).toBeGreaterThan(1);
  });
});

describe("matchAgents", () => {
  const list = [agent({ name: "billing", tools: ["calculator"] }), agent({ name: "front", description: "Front desk that routes questions", model: "gpt4o" })];
  it("matches the name, description, tags or model, whatever the case", () => {
    expect(matchAgents(list, "BILL").map((item) => item.name)).toEqual(["billing"]);
    expect(matchAgents(list, "routes").map((item) => item.name)).toEqual(["front"]);
    expect(matchAgents(list, "calc").map((item) => item.name)).toEqual(["billing"]);
    expect(matchAgents(list, "GPT4").map((item) => item.name)).toEqual(["front"]);
  });
  it("returns everything for a blank search and nothing for a miss", () => {
    expect(matchAgents(list, "  ")).toHaveLength(2);
    expect(matchAgents(list, "zzz")).toEqual([]);
  });
});

describe("filterByStatus", () => {
  it("keeps the agents with a version waiting on staging for 'waiting', and every agent for the others", () => {
    const list = [agent({ name: "a", staging_version: 2 }), agent({ name: "b" }), agent({ name: "c", staging_version: null })];
    expect(filterByStatus(list, "waiting").map((item) => item.name)).toEqual(["a"]);
    expect(filterByStatus(list, "live")).toHaveLength(3);
    expect(filterByStatus(list, "all")).toHaveLength(3);
  });
});

describe("sortAgents", () => {
  const list = [
    agent({ name: "delta", updated_at: "2026-11-01T10:00:00Z" }),
    agent({ name: "alpha" }),
    agent({ name: "charlie", updated_at: "2026-11-03T10:00:00Z" }),
    agent({ name: "bravo", updated_at: "not a date" })
  ];
  it("sorts by name", () => {
    expect(sortAgents(list, "name").map((item) => item.name)).toEqual(["alpha", "bravo", "charlie", "delta"]);
  });
  it("sorts newest first, with agents that have no usable time last, by name", () => {
    expect(sortAgents(list, "updated").map((item) => item.name)).toEqual(["charlie", "delta", "alpha", "bravo"]);
  });
  it("puts the starred ones first, each part by name", () => {
    expect(sortAgents(list, "starred", new Set(["delta", "bravo"])).map((item) => item.name)).toEqual(["bravo", "delta", "alpha", "charlie"]);
  });
  it("does not change the list it was given", () => {
    const before = list.map((item) => item.name);
    sortAgents(list, "updated");
    expect(list.map((item) => item.name)).toEqual(before);
  });
});

describe("updatedLabel", () => {
  const now = new Date("2026-11-03T12:00:00Z");
  it("says how long ago in plain words", () => {
    expect(updatedLabel("2026-11-03T10:00:00Z", now)).toBe("Updated 2 hours ago");
    expect(updatedLabel("2026-11-03T11:59:40Z", now)).toBe("Updated just now");
    expect(updatedLabel("2026-11-02T10:00:00Z", now)).toBe("Updated yesterday");
    expect(updatedLabel("2026-10-30T12:00:00Z", now)).toBe("Updated 4 days ago");
  });
  it("gives a date for anything older than a week, and nothing for a missing or unreadable time", () => {
    expect(updatedLabel("2026-09-01T12:00:00Z", now)).toMatch(/^Updated .*2026/);
    expect(updatedLabel(null, now)).toBe("");
    expect(updatedLabel(undefined, now)).toBe("");
    expect(updatedLabel("nope", now)).toBe("");
  });
});

describe("what this browser remembers", () => {
  it("round-trips the layout, the order and the chip", () => {
    writePrefs({ layout: "list", sort: "updated", chip: "platform" });
    expect(readPrefs()).toEqual({ layout: "list", sort: "updated", chip: "platform" });
  });

  it("falls back to the defaults for anything missing, wrong or unreadable", () => {
    expect(readPrefs()).toEqual(DEFAULT_PREFS);
    window.localStorage.setItem(PREFS_KEY, "{broken");
    expect(readPrefs()).toEqual(DEFAULT_PREFS);
    window.localStorage.setItem(PREFS_KEY, JSON.stringify({ layout: "wide", sort: 3, chip: "" }));
    expect(readPrefs()).toEqual(DEFAULT_PREFS);
    window.localStorage.setItem(PREFS_KEY, JSON.stringify({ layout: "list" }));
    expect(readPrefs()).toEqual({ ...DEFAULT_PREFS, layout: "list" });
  });

  it("round-trips the stars and ignores a value that is not a list of names", () => {
    writeStars(["a", "b"]);
    expect(readStars()).toEqual(["a", "b"]);
    window.localStorage.setItem(STARS_KEY, JSON.stringify([1, "x", null]));
    expect(readStars()).toEqual(["x"]);
    window.localStorage.setItem(STARS_KEY, "oops");
    expect(readStars()).toEqual([]);
  });

  it("never throws when the browser refuses to store or to read", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("denied"); });
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("denied"); });
    expect(() => writePrefs(DEFAULT_PREFS)).not.toThrow();
    expect(() => writeStars(["a"])).not.toThrow();
    expect(readPrefs()).toEqual(DEFAULT_PREFS);
    expect(readStars()).toEqual([]);
  });
});
