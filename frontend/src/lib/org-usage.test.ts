import { describe, expect, it } from "vitest";

import { barWidth, formatDay, formatShare, formatSpan, formatTokens, personLabel, workspaceLabel, type Names } from "./org-usage";

const names: Names = { people: new Map([["u1", { name: "Ada", email: "ada@x.io" }], ["u2", { name: "", email: "bob@x.io" }]]), workspaces: new Map([["p1", "Finance"]]) };

describe("org usage helpers", () => {
  it("writes tokens with separators", () => {
    expect(formatTokens(1234567)).toBe("1,234,567");
    expect(formatTokens(0)).toBe("0");
  });

  it("writes a share as a whole percent, and never rounds real use down to nothing", () => {
    expect(formatShare(50, 200)).toBe("25%");
    expect(formatShare(1, 1000)).toBe("<1%");
    expect(formatShare(0, 1000)).toBe("0%");
    expect(formatShare(5, 0)).toBe("0%");
  });

  it("gives a bar a visible width when there is any use, and none when there is none", () => {
    expect(barWidth(0, 100)).toBe(0);
    expect(barWidth(100, 100)).toBe(100);
    expect(barWidth(0.1, 1000)).toBe(2);
    expect(barWidth(5, 0)).toBe(0);
  });

  it("reads a day as written, whatever the time zone", () => {
    expect(formatDay("2026-11-04")).toBe("4 Nov");
    expect(formatDay("2026-01-31")).toBe("31 Jan");
    expect(formatDay("garbage")).toBe("garbage");
  });

  it("names people by name, then e-mail, and keeps a former member's id short", () => {
    expect(personLabel("u1", names)).toBe("Ada");
    expect(personLabel("u2", names)).toBe("bob@x.io");
    expect(personLabel("user_01HXYZABCDEFGHIJ", names)).toBe("Former member (EFGHIJ)");
    expect(personLabel("u_gone", names)).toBe("Former member (u_gone)");
  });

  it("names workspaces, 'No workspace' for none, and a deleted one by a short id", () => {
    expect(workspaceLabel("p1", names)).toBe("Finance");
    expect(workspaceLabel(null, names)).toBe("No workspace");
    expect(workspaceLabel("proj_0123456789", names)).toBe("Deleted workspace (456789)");
  });

  it("writes a span of days, and one day as itself: never '5 Nov to 5 Nov'", () => {
    expect(formatSpan("2026-11-01", "2026-11-05")).toBe("1 Nov to 5 Nov");
    expect(formatSpan("2026-11-05", "2026-11-05")).toBe("5 Nov");
  });
});
