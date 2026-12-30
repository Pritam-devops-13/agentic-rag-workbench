import { describe, expect, it } from "vitest";

import { limitLabel, MODE_LABEL, parseGuardrails } from "./agent-guardrails";

const FULL = {
  mode: "enforce",
  input_checks: [{ key: "prompt_injection", label: "Prompt injection", description: "Refused." }],
  output_pii: "redact",
  output_redacts: ["email", "api_key"],
  daily_token_budget: 100000,
  tenant_daily_token_quota: 0,
  tenant_requests_per_minute: 120,
  per_agent_overrides: false
};

describe("parseGuardrails", () => {
  it("reads the policy the server reports", () => {
    expect(parseGuardrails(FULL)).toEqual({
      mode: "enforce",
      inputChecks: [{ key: "prompt_injection", label: "Prompt injection", description: "Refused." }],
      outputPii: "redact",
      outputRedacts: ["Email", "Api key"],
      dailyTokenBudget: 100000,
      tenantDailyTokenQuota: 0,
      tenantRequestsPerMinute: 120
    });
  });

  it("is null for anything that is not a policy, so the screen says so instead of guessing", () => {
    expect(parseGuardrails(null)).toBeNull();
    expect(parseGuardrails([])).toBeNull();
    expect(parseGuardrails("enforce")).toBeNull();
    expect(parseGuardrails({ mode: "strict" })).toBeNull();
    expect(parseGuardrails({})).toBeNull();
  });

  it("words a field an older server left out, and keeps an empty list empty", () => {
    const sparse = parseGuardrails({ mode: "monitor" });
    expect(sparse?.inputChecks.map((check) => check.label)).toEqual(["Prompt injection", "Unsafe content"]);
    expect(sparse?.outputRedacts.length).toBeGreaterThan(0);
    expect(sparse?.dailyTokenBudget).toBeNull();
    expect(parseGuardrails({ mode: "monitor", input_checks: [] })?.inputChecks).toEqual([]);
  });

  it("accepts the other names a redaction list may come under, and plain strings as checks", () => {
    expect(parseGuardrails({ mode: "off", output_redactions: ["phone"], input_checks: ["prompt_injection"] })).toMatchObject({ outputRedacts: ["Phone"], inputChecks: [{ label: "Prompt injection" }] });
  });

  it("keeps a redaction that already reads as a label, and turns a key into one", () => {
    expect(parseGuardrails({ mode: "enforce", output_redacts: ["E-mail addresses", "api_key"] })?.outputRedacts).toEqual(["E-mail addresses", "Api key"]);
  });

  it("treats anything but 'allow' as redacting, and ignores a limit that is not a number", () => {
    expect(parseGuardrails({ mode: "enforce", output_pii: "allow" })?.outputPii).toBe("allow");
    expect(parseGuardrails({ mode: "enforce", output_pii: "weird", daily_token_budget: "lots" })).toMatchObject({ outputPii: "redact", dailyTokenBudget: null });
  });
});

describe("the words for a policy", () => {
  it("names each mode", () => {
    expect(MODE_LABEL).toEqual({ enforce: "Enforced", monitor: "Monitoring only", off: "Off" });
  });

  it("says 'No limit' for 0, 'Not reported' for unknown, and the amount otherwise", () => {
    expect(limitLabel(0, "tokens")).toBe("No limit");
    expect(limitLabel(null, "tokens")).toBe("Not reported");
    expect(limitLabel(100000, "tokens")).toBe("100,000 tokens");
  });
});
