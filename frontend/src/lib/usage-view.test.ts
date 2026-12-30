import { describe, expect, it } from "vitest";

import type { OrgUsage, UsageTotals } from "./org-usage";
import { activeDays, csvCell, csvFilename, filterRows, formatBig, formatCompact, isLabelled, labelStep, lastActiveDay, niceScale, observations, percentOf, seriesValue, tokensPerCall, usageCsv, valueLabelled } from "./usage-view";

const tally = (total: number, calls = 1): UsageTotals => ({ calls, input_tokens: Math.round(total * 0.8), output_tokens: Math.round(total * 0.2), total_tokens: total, estimated_tokens: 0 });

describe("percentOf", () => {
  it("gives one decimal, and no pointless .0", () => {
    expect(percentOf(7, 19)).toBe("36.8%");
    expect(percentOf(12, 19)).toBe("63.2%");
    expect(percentOf(1, 2)).toBe("50%");
    expect(percentOf(19, 19)).toBe("100%");
  });
  it("says a sliver is a sliver, and nothing is nothing", () => {
    expect(percentOf(1, 10000)).toBe("<0.1%");
    expect(percentOf(0, 100)).toBe("0%");
    expect(percentOf(5, 0)).toBe("0%");
  });
});

describe("tokensPerCall", () => {
  it("is the average call, in whole tokens, and null without calls", () => {
    expect(tokensPerCall(tally(19, 1))).toBe(19);
    expect(tokensPerCall(tally(1000, 3))).toBe(333);
    expect(tokensPerCall(tally(0, 0))).toBeNull();
  });
});

describe("seriesValue", () => {
  it("picks what was sent, what was written, or everything", () => {
    const day = { calls: 1, input_tokens: 7, output_tokens: 12, total_tokens: 19, estimated_tokens: 0 };
    expect([seriesValue(day, "sent"), seriesValue(day, "written"), seriesValue(day, "all")]).toEqual([7, 12, 19]);
  });
});

describe("formatCompact", () => {
  it("writes small figures out and long ones short", () => {
    expect([950, 9999, 12_300, 125_000, 1_200_000, 25_000_000].map(formatCompact)).toEqual(["950", "9,999", "12.3k", "125k", "1.2M", "25M"]);
    expect(formatCompact(20_000)).toBe("20k");
  });
});

describe("formatBig", () => {
  it("writes a very large count short, with one decimal and no pointless .0", () => {
    expect([12_345_678, 10_000_000, 99_960_000, 250_000_000, 1_234_000_000, 3_000_000_000].map(formatBig)).toEqual(["12.3M", "10M", "100M", "250M", "1.2B", "3B"]);
  });
});

describe("niceScale", () => {
  it("rounds the top up to a round number and the gridlines are whole", () => {
    expect(niceScale(12)).toEqual({ top: 15, ticks: [0, 5, 10, 15] });
    expect(niceScale(20)).toEqual({ top: 20, ticks: [0, 5, 10, 15, 20] });
    expect(niceScale(1)).toEqual({ top: 1, ticks: [0, 1] });
    expect(niceScale(3)).toEqual({ top: 3, ticks: [0, 1, 2, 3] });
    expect(niceScale(4800)).toEqual({ top: 5000, ticks: [0, 1000, 2000, 3000, 4000, 5000] });
    expect(niceScale(7)).toEqual({ top: 8, ticks: [0, 2, 4, 6, 8] });
    expect(niceScale(19)).toEqual({ top: 20, ticks: [0, 5, 10, 15, 20] });
  });
  it("never leaves the tallest bar above the top, whatever the figure", () => {
    for (const max of [1, 2, 7, 13, 99, 101, 1234, 56_789, 3_000_000]) {
      const { top, ticks } = niceScale(max);
      expect(top).toBeGreaterThanOrEqual(max);
      expect(ticks.at(-1)).toBe(top);
      expect(ticks.every((tick) => Number.isInteger(tick))).toBe(true);
      expect(ticks.length).toBeLessThanOrEqual(6); // never a ruler
    }
  });
  it("copes with nothing used", () => {
    expect(niceScale(0)).toEqual({ top: 1, ticks: [0, 1] });
    expect(niceScale(Number.NaN)).toEqual({ top: 1, ticks: [0, 1] });
  });
});

describe("the dates under the chart", () => {
  it("labels every day up to ten, then spaces them out", () => {
    expect(labelStep(5)).toBe(1);
    expect(labelStep(10)).toBe(1);
    expect(labelStep(30)).toBe(4);
    expect(Array.from({ length: 5 }, (_, i) => isLabelled(i, 5))).toEqual([true, true, true, true, true]);
    const month = Array.from({ length: 30 }, (_, i) => isLabelled(i, 30));
    expect(month.filter(Boolean).length).toBeLessThanOrEqual(9);
    expect(month[0]).toBe(true);
  });
  it("labels the last day only when it is not squeezed against the one before it", () => {
    expect(isLabelled(29, 30)).toBe(false); // 28 is labelled and next to it
    expect(isLabelled(30, 31)).toBe(true); // two days after 28
  });
});

describe("valueLabelled", () => {
  it("shows every figure for a short period, skipping quiet days", () => {
    expect([...valueLabelled([0, 5, 0, 9])]).toEqual([1, 3]);
  });
  it("shows only the peak for a long one", () => {
    const values = Array.from({ length: 30 }, (_, i) => (i === 17 ? 90 : i));
    expect([...valueLabelled(values)]).toEqual([17]);
    expect([...valueLabelled(Array(30).fill(0))]).toEqual([]);
  });
});

describe("days", () => {
  const days = [{ day: "2026-11-01", ...tally(0, 0) }, { day: "2026-11-02", ...tally(10) }, { day: "2026-11-03", ...tally(0, 0) }, { day: "2026-11-04", ...tally(30) }, { day: "2026-11-05", ...tally(0, 0) }];
  it("counts the days with use and finds the last one", () => {
    expect(activeDays(days)).toEqual({ active: 2, of: 5 });
    expect(lastActiveDay(days)).toBe("2026-11-04");
    expect(lastActiveDay([{ day: "2026-11-01", ...tally(0, 0) }])).toBeNull();
  });
});

describe("filterRows", () => {
  const rows = [{ label: "Ada Lovelace", note: "ada@example.com" }, { label: "Grace Hopper", note: "grace@navy.mil" }, { label: "Former member" }];
  it("matches the name or the second line, ignoring case", () => {
    expect(filterRows(rows, "  ADA ").map((row) => row.label)).toEqual(["Ada Lovelace"]);
    expect(filterRows(rows, "navy").map((row) => row.label)).toEqual(["Grace Hopper"]);
    expect(filterRows(rows, "")).toBe(rows);
    expect(filterRows(rows, "zzz")).toEqual([]);
  });
});

const USAGE = (over: Partial<OrgUsage> = {}): OrgUsage => ({
  period: "month", first: "2026-11-01", last: "2026-11-05", totals: tally(19, 1),
  by_day: [{ day: "2026-11-05", ...tally(19, 1) }],
  by_model: [{ model: "luna", ...tally(19, 1) }], by_workspace: [{ project_id: null, ...tally(19, 1) }],
  by_user: [{ user_id: "u1", ...tally(19, 1) }], by_workspace_user: [{ project_id: null, user_id: "u1", ...tally(19, 1) }],
  ...over
});
const model = (name: string) => ({ luna: "gpt-6-luna" })[name as "luna"] ?? name;
const person = (id: string) => ({ u1: "Ada Lovelace" })[id as "u1"] ?? id;

describe("observations", () => {
  it("says nothing about a single model, a single person and a single day: there is nothing to compare", () => {
    expect(observations(USAGE(), model, person)).toEqual([]);
  });
  it("notes a model that accounts for most of the use, by its provider's id", () => {
    const usage = USAGE({ totals: tally(1000, 10), by_model: [{ model: "luna", ...tally(850, 8) }, { model: "haiku", ...tally(150, 2) }] });
    expect(observations(usage, model, person)).toEqual(["gpt-6-luna accounts for 85% of all tokens."]);
    expect(observations({ ...usage, by_model: [{ model: "luna", ...tally(600, 8) }, { model: "haiku", ...tally(400, 2) }] }, model, person)).toEqual([]); // not most of it
  });
  it("notes a person who used half or more, only when there are others", () => {
    const three = USAGE({ totals: tally(100, 5), by_user: [{ user_id: "u1", ...tally(60, 3) }, { user_id: "u2", ...tally(30, 1) }, { user_id: "u3", ...tally(10, 1) }] });
    expect(observations(three, model, person)).toEqual(["Ada Lovelace used 60% of all tokens."]);
    expect(observations({ ...three, by_user: three.by_user.slice(0, 2) }, model, person)).toEqual([]);
  });
  it("notes a day far busier than the usual one, from three days of use on", () => {
    const days = [{ day: "2026-11-01", ...tally(100) }, { day: "2026-11-02", ...tally(100) }, { day: "2026-11-03", ...tally(100) }, { day: "2026-11-04", ...tally(700) }];
    expect(observations(USAGE({ totals: tally(1000, 4), by_day: days }), model, person)).toEqual(["4 Nov was the busiest day: 700 tokens, 2.8 times the average day with use."]);
    expect(observations(USAGE({ totals: tally(1000, 4), by_day: days.slice(0, 2) }), model, person)).toEqual([]);
    expect(observations(USAGE({ totals: tally(400, 4), by_day: days.map((day) => ({ ...day, ...tally(100) })) }), model, person)).toEqual([]); // an even week
  });
  it("says nothing when nothing was used", () => {
    expect(observations(USAGE({ totals: tally(0, 0) }), model, person)).toEqual([]);
  });
});

describe("csvCell", () => {
  it("quotes what needs it and leaves the rest", () => {
    expect(csvCell("plain")).toBe("plain");
    expect(csvCell("Lovelace, Ada")).toBe('"Lovelace, Ada"');
    expect(csvCell('say "hi"')).toBe('"say ""hi"""');
    expect(csvCell("two\nlines")).toBe('"two\nlines"');
    expect(csvCell(42)).toBe("42");
  });
  it("writes a name that a spreadsheet would run as a formula as text instead", () => {
    expect(csvCell("=HYPERLINK(\"http://evil\")")).toBe('"\'=HYPERLINK(""http://evil"")"');
    expect(csvCell("+1 555")).toBe("'+1 555");
    expect(csvCell("-2+3")).toBe("'-2+3");
    expect(csvCell("@sum")).toBe("'@sum");
    expect(csvCell("\tcmd")).toBe("'\tcmd");
    expect(csvCell("a=b")).toBe("a=b"); // only a leading sign matters
  });
});

describe("usageCsv", () => {
  const names = { model, workspace: (id: string | null) => (id === null ? "No workspace" : "Finance"), person: (id: string) => ({ name: person(id), detail: "ada@example.com" }) };
  it("is one flat table: a row per day, model, workspace, person and person within workspace", () => {
    const csv = usageCsv(USAGE(), names);
    expect(csv.startsWith("﻿")).toBe(true);
    expect(csv.split("\r\n").filter(Boolean)).toEqual([
      "﻿section,name,detail,sent_tokens,written_tokens,total_tokens,calls",
      "day,2026-11-05,,15,4,19,1",
      "model,gpt-6-luna,,15,4,19,1",
      "workspace,No workspace,,15,4,19,1",
      "person,Ada Lovelace,ada@example.com,15,4,19,1",
      "workspace_person,Ada Lovelace,No workspace,15,4,19,1"
    ]);
  });
  it("cannot be turned into a formula by a name someone chose", () => {
    const hostile = { ...names, person: () => ({ name: "=cmd|' /C calc'!A0", detail: "x" }) };
    expect(usageCsv(USAGE(), hostile)).toContain("person,'=cmd|' /C calc'!A0,x,");
  });
});

describe("csvFilename", () => {
  it("names the days it covers", () => {
    expect(csvFilename(USAGE())).toBe("token-usage_2026-11-01_to_2026-11-05.csv");
  });
});
