import { describe, expect, it } from "vitest";

import { describeChange, describeDefaultsChange, modelsText, parseAmount, parseWhole, shareLabel, type AuditLine, type ShareLine } from "./limits";

const line = (over: Partial<AuditLine>): AuditLine => ({ id: 1, at: "2026-11-05T09:00:00Z", actor_id: "u", actor_role: "supervisor", about: "organization", workspace_id: null, field: "monthly_budget_usd", before: null, after: 100, ...over });

describe("limits helpers", () => {
  it("reads a dollar amount, blank as none, and refuses anything else", () => {
    expect(parseAmount("")).toBeNull();
    expect(parseAmount("  ")).toBeNull();
    expect(parseAmount("12")).toBe(12);
    expect(parseAmount("12.5")).toBe(12.5);
    expect(parseAmount("0")).toBe(0);
    for (const bad of ["-1", "1e3", "abc", "1,000", "12.12345", "$5", "5 5"]) expect(parseAmount(bad), bad).toBeUndefined();
    expect(parseAmount("1000000001")).toBeUndefined();
  });

  it("reads tokens per minute as a whole number of at least one", () => {
    expect(parseWhole("")).toBeNull();
    expect(parseWhole("20,000")).toBe(20000);
    for (const bad of ["0", "-5", "1.5", "abc", "12345678901"]) expect(parseWhole(bad), bad).toBeUndefined();
  });

  it("names a share line, 'Everything else' for none, and a deleted workspace by a short id", () => {
    const share = (project_id: string | null, name: string | null): ShareLine => ({ project_id, name, share_usd: null, spent_usd: 0, percent: null, state: "none" });
    expect(shareLabel(share("p1", "Finance"))).toBe("Finance");
    expect(shareLabel(share(null, null))).toBe("Everything else");
    expect(shareLabel(share("proj_0123456789", null))).toBe("Deleted workspace (456789)");
  });

  it("says a change in words", () => {
    expect(describeChange(line({}))).toBe("monthly budget: none to $100.00");
    expect(describeChange(line({ field: "budget_mode", before: "hard", after: "soft" }))).toBe("budget mode: hard to soft");
    expect(describeChange(line({ field: "tokens_per_minute", before: 5000, after: null }))).toBe("tokens per minute: 5,000 to none");
    expect(describeChange(line({ field: "allowed_models", before: null, after: ["haiku", "luna"] }))).toBe("allowed models: every model to haiku, luna");
    expect(describeChange(line({ about: "workspace", workspace_id: "p1", actor_role: "admin", before: 40, after: null }))).toBe("share: $40.00 to none");
  });
});

describe("models named by their provider", () => {
  const label = (name: string) => ({ haiku: "claude-haiku-5-5", luna: "gpt-6-luna" })[name as "haiku" | "luna"] ?? name;
  const at = (before: unknown, after: unknown, field = "default_models"): AuditLine => ({ id: 1, at: "2026-11-05T10:00:00Z", actor_id: "u", actor_role: "supervisor", about: "organization", workspace_id: null, field, before, after });

  it("names the models of a change by their ids, and by their names without a labeller", () => {
    const change = at(["haiku"], ["haiku", "luna"], "allowed_models");
    expect(describeChange(change, label)).toBe("allowed models: claude-haiku-5-5 to claude-haiku-5-5, gpt-6-luna");
    expect(describeChange(change)).toBe("allowed models: haiku to haiku, luna");
  });

  it("titles a change to the default models by the ids, and keeps the names in the lists it returns", () => {
    expect(describeDefaultsChange(at(["haiku"], ["haiku", "luna"]), label)).toMatchObject({ title: "Added gpt-6-luna", added: ["luna"] });
    expect(describeDefaultsChange(at(["haiku", "luna"], ["haiku"]), label).title).toBe("Removed gpt-6-luna");
    expect(describeDefaultsChange(at(["haiku"], ["luna"]), label).title).toBe("Added gpt-6-luna; removed claude-haiku-5-5");
    expect(describeDefaultsChange(at(["haiku"], ["haiku", "luna"])).title).toBe("Added luna");
  });

  it("lists the models someone may use by their ids", () => {
    expect(modelsText(["haiku", "luna"], label)).toBe("claude-haiku-5-5, gpt-6-luna");
    expect(modelsText(["haiku"])).toBe("haiku");
    expect(modelsText(null, label)).toBe("every model the platform offers");
  });
});
