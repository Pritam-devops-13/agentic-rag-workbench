import { describe, expect, it } from "vitest";

import { eventLabel, formatBytes, formatDate, formatDateTime, formatRelative, groupByDay } from "./format";

describe("format", () => {
  it("shows KB below a megabyte and never 0 KB", () => {
    expect(formatBytes(10)).toBe("1 KB");
    expect(formatBytes(2048)).toBe("2 KB");
    expect(formatBytes(3 * 1_048_576)).toBe("3.0 MB");
  });

  it("returns an empty string for a missing or unreadable date", () => {
    expect(formatDateTime(null)).toBe("");
    expect(formatDateTime(undefined)).toBe("");
    expect(formatDateTime("not a date")).toBe("");
    expect(formatDateTime("2026-10-28T14:05:00Z")).toMatch(/2026/);
  });

  it("names known ledger events and shows an unknown one as written", () => {
    expect(eventLabel("rolled_back")).toBe("Rolled back");
    expect(eventLabel("discarded")).toBe("Draft discarded");
    expect(eventLabel("re_indexed")).toBe("re indexed");
  });
});

describe("formatRelative", () => {
  const now = new Date("2026-10-30T12:00:00Z");
  it.each([
    ["2026-10-30T11:59:40Z", "Just now"],
    ["2026-10-30T11:48:00Z", "12 minutes ago"],
    ["2026-10-30T11:00:00Z", "1 hour ago"],
    ["2026-10-29T09:00:00Z", "Yesterday"],
    ["2026-10-27T12:00:00Z", "3 days ago"]
  ])("%s -> %s", (value, expected) => expect(formatRelative(value, now)).toBe(expected));
  it("shows a date after a week and nothing for bad input", () => {
    expect(formatRelative("2026-09-01T00:00:00Z", now)).toMatch(/2026/);
    expect(formatRelative(null, now)).toBe("");
    expect(formatRelative("nope", now)).toBe("");
  });
});

describe("groupByDay", () => {
  const now = new Date(2026, 9, 30, 15, 0, 0);
  const at = (day: number, hour = 9) => ({ updated_at: new Date(2026, 9, day, hour, 0, 0).toISOString() });
  it("groups newest-first rows by the viewer's calendar day and keeps their order", () => {
    const rows = [{ id: "a", ...at(30, 14) }, { id: "b", ...at(30, 1) }, { id: "c", ...at(29, 23) }, { id: "d", ...at(26) }, { id: "e", ...at(23) }, { id: "f", ...at(2) }];
    const groups = groupByDay(rows, now);
    expect(groups.map((g) => g.label)).toEqual(["Today", "Yesterday", "Previous 7 days", "Earlier"]);
    expect(groups.map((g) => g.items.map((i) => i.id).join(""))).toEqual(["ab", "c", "d", "ef"]);
  });
  it("puts an unreadable date under Earlier instead of dropping the row", () => {
    expect(groupByDay([{ updated_at: "nope" }], now)).toEqual([{ label: "Earlier", items: [{ updated_at: "nope" }] }]);
    expect(groupByDay([], now)).toEqual([]);
  });
});

describe("formatDate", () => {
  it("shows the day, month and year, and nothing for a missing or invalid value", () => {
    expect(formatDate("2026-11-02T10:00:00Z")).toMatch(/2026/);
    expect(formatDate("2026-11-02T10:00:00Z")).not.toMatch(/:/);
    expect(formatDate(null)).toBe("");
    expect(formatDate("not a date")).toBe("");
  });
});
