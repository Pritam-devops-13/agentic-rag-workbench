import { describe, expect, it } from "vitest";

import type { AgentDraft, RegistryAgentDetail } from "@/lib/types";

import { NAME_PATTERN, draftForRequest, draftFrom, draftsEqual, emptyDraft, normalizeDraft, parseAgentRequest, suggestAgentName, validateDraft } from "./agent-draft";

const GOOD: AgentDraft = { description: "Answers questions about billing", instructions: "You handle billing.", model: null, tools: ["calculator"], handoffs: [], handoff_mode: "none", max_steps: 4, max_tokens: null, top_p: null, temperature: null };
const DETAIL: RegistryAgentDetail = { name: "billing", description: "Answers questions about billing", version: 2, handoff_mode: "model", handoffs: ["support"], tools: ["date"], model: "local", source: "organization", model_id: null, instructions: "You handle billing.", max_steps: 6, editable: true, versions: [], warnings: [] };

describe("validateDraft", () => {
  it("accepts a good agent, new or as a new version", () => {
    expect(validateDraft("billing", GOOD)).toEqual({});
    expect(validateDraft(null, GOOD)).toEqual({});
  });

  it("refuses names the API would", () => {
    for (const bad of ["", "a", "Billing", "1billing", "bill_ing", "x".repeat(64), "with space"]) {
      expect(validateDraft(bad, GOOD).name, bad).toMatch(/2 to 63 characters/);
    }
    for (const reserved of ["agent", "auto", "options"]) expect(validateDraft(reserved, GOOD).name).toMatch(/reserved/);
  });

  it("does not ask for a name when the agent already has one", () => {
    expect(validateDraft(null, GOOD).name).toBeUndefined();
  });

  it("wants a description that is long enough to route on, and not too long", () => {
    expect(validateDraft("billing", { ...GOOD, description: "short" }).description).toMatch(/10 to 500/);
    expect(validateDraft("billing", { ...GOOD, description: "x".repeat(501) }).description).toMatch(/10 to 500/);
    expect(validateDraft("billing", { ...GOOD, description: "   padded   " }).description).toBeDefined();
  });

  it("wants instructions, within the server's limit", () => {
    expect(validateDraft("billing", { ...GOOD, instructions: "  " }).instructions).toMatch(/Write the instructions/);
    expect(validateDraft("billing", { ...GOOD, instructions: "x".repeat(101) }, { max_steps: 10, instructions_chars: 100, agents_per_organization: 5 }).instructions).toMatch(/under 100/);
  });

  it("needs targets exactly as the mode says", () => {
    expect(validateDraft("billing", { ...GOOD, handoff_mode: "model" }).handoffs).toMatch(/at least one/);
    expect(validateDraft("billing", { ...GOOD, handoff_mode: "model", handoffs: ["a-one", "b-two"] }).handoffs).toBeUndefined();
    expect(validateDraft("billing", { ...GOOD, handoff_mode: "fixed", handoffs: [] }).handoffs).toMatch(/the one agent/);
    expect(validateDraft("billing", { ...GOOD, handoff_mode: "fixed", handoffs: ["a-one", "b-two"] }).handoffs).toMatch(/the one agent/);
    expect(validateDraft("billing", { ...GOOD, handoff_mode: "fixed", handoffs: ["a-one"] }).handoffs).toBeUndefined();
  });

  it("does not let an agent hand off to itself", () => {
    expect(validateDraft("billing", { ...GOOD, handoff_mode: "model", handoffs: ["billing"] }).handoffs).toMatch(/itself/);
  });

  it("keeps the steps a whole number within the limit", () => {
    for (const bad of [0, 11, 2.5, Number.NaN]) expect(validateDraft("billing", { ...GOOD, max_steps: bad }).max_steps, String(bad)).toMatch(/1 to 10/);
    expect(validateDraft("billing", { ...GOOD, max_steps: 10 }).max_steps).toBeUndefined();
  });
});

describe("generation settings", () => {
  const withSettings = (over: Partial<AgentDraft>): AgentDraft => ({ ...GOOD, ...over });

  it("accepts the platform default (all empty) and values inside the bounds, edges included", () => {
    expect(validateDraft("billing", GOOD)).toEqual({});
    expect(validateDraft("billing", withSettings({ max_tokens: 1, top_p: 1, temperature: 0 }))).toEqual({});
    expect(validateDraft("billing", withSettings({ max_tokens: 32768, top_p: 0.05, temperature: 2 }))).toEqual({});
  });

  it("refuses values outside the bounds, fractions for tokens, and text that is not a number", () => {
    const errors = validateDraft("billing", withSettings({ max_tokens: 0, top_p: 0, temperature: 2.1 }));
    expect(Object.keys(errors).sort()).toEqual(["max_tokens", "temperature", "top_p"]);
    expect(validateDraft("billing", withSettings({ max_tokens: 32769 })).max_tokens).toBeDefined();
    expect(validateDraft("billing", withSettings({ max_tokens: 10.5 })).max_tokens).toBeDefined();
    expect(validateDraft("billing", withSettings({ top_p: 1.01 })).top_p).toBeDefined();
    expect(validateDraft("billing", withSettings({ temperature: -0.1 })).temperature).toBeDefined();
    expect(Object.keys(validateDraft("billing", withSettings({ max_tokens: Number.NaN, top_p: Number.NaN, temperature: Number.NaN }))).sort()).toEqual(["max_tokens", "temperature", "top_p"]);
  });

  it("starts a new version from the agent's settings, and treats an older API's missing fields as the default", () => {
    expect(draftFrom({ ...DETAIL, max_tokens: 512, top_p: 0.9, temperature: 0.2 })).toMatchObject({ max_tokens: 512, top_p: 0.9, temperature: 0.2 });
    expect(draftFrom(DETAIL)).toMatchObject({ max_tokens: null, top_p: null, temperature: null });
  });

  it("sends an emptied box as null, never NaN", () => {
    expect(normalizeDraft(withSettings({ max_tokens: Number.NaN, top_p: null, temperature: 0 }))).toMatchObject({ max_tokens: null, top_p: null, temperature: 0 });
  });
});

describe("normalizeDraft", () => {
  it("trims the text", () => {
    expect(normalizeDraft({ ...GOOD, description: "  Answers billing questions ", instructions: " Do it.\n" })).toMatchObject({ description: "Answers billing questions", instructions: "Do it." });
  });

  it("sends no targets for an agent that does not hand off", () => {
    expect(normalizeDraft({ ...GOOD, handoff_mode: "none", handoffs: ["support"] }).handoffs).toEqual([]);
    expect(normalizeDraft({ ...GOOD, handoff_mode: "model", handoffs: ["support"] }).handoffs).toEqual(["support"]);
  });
});

describe("drafts", () => {
  it("starts empty with safe defaults", () => {
    expect(emptyDraft()).toEqual({ description: "", instructions: "", model: null, tools: [], handoffs: [], handoff_mode: "none", max_steps: 4, max_tokens: null, top_p: null, temperature: null, approval_mode: "risk" });
  });

  it("starts a new version from the agent as it is, without sharing its arrays", () => {
    const draft = draftFrom(DETAIL);
    expect(draft).toEqual({ description: DETAIL.description, instructions: DETAIL.instructions, model: "local", tools: ["date"], handoffs: ["support"], handoff_mode: "model", max_steps: 6, max_tokens: null, top_p: null, temperature: null, approval_mode: "risk" });
    draft.tools.push("calculator");
    expect(DETAIL.tools).toEqual(["date"]);
  });
});

describe("suggestAgentName", () => {
  it("lowercases and joins words with hyphens", () => {
    expect(suggestAgentName("Ticket Triage")).toBe("ticket-triage");
    expect(suggestAgentName("  Billing   Help_Desk ")).toBe("billing-help-desk");
  });

  it("drops what a name may not hold and what it may not start or end with", () => {
    expect(suggestAgentName("Q&A bot!")).toBe("qa-bot");
    expect(suggestAgentName("123 Legal (EU)")).toBe("legal-eu");
    expect(suggestAgentName("-- spaced -- out --")).toBe("spaced-out");
  });

  it("cuts to 63 characters without a trailing hyphen, and always matches the pattern or is empty", () => {
    const long = suggestAgentName(`${"word ".repeat(30)}`);
    expect(long.length).toBeLessThanOrEqual(63);
    expect(long.endsWith("-")).toBe(false);
    for (const raw of ["Ticket Triage", "x", "123", "", "Q&A", long]) {
      const name = suggestAgentName(raw);
      expect(name === "" || NAME_PATTERN.test(name)).toBe(true);
    }
    expect(suggestAgentName("x")).toBe("");
    expect(suggestAgentName("")).toBe("");
  });
});

describe("parseAgentRequest", () => {
  it("reads a build request from the address", () => {
    expect(parseAgentRequest("?request=req_ab12&name=Ticket%20Triage&purpose=Sorts%20tickets&project=p1")).toEqual({ requestId: "req_ab12", name: "Ticket Triage", purpose: "Sorts tickets", projectId: "p1", deleteAgent: null });
  });

  it("reads a delete request", () => {
    expect(parseAgentRequest("?request=req_ab12&delete=old-bot&project=p1")).toMatchObject({ requestId: "req_ab12", deleteAgent: "old-bot", name: "", projectId: "p1" });
  });

  it("is null without a request, or with an id that could not be one", () => {
    expect(parseAgentRequest("")).toBeNull();
    expect(parseAgentRequest("?name=x")).toBeNull();
    expect(parseAgentRequest("?request=")).toBeNull();
    expect(parseAgentRequest("?request=a/b")).toBeNull();
    expect(parseAgentRequest(`?request=${"a".repeat(65)}`)).toBeNull();
  });

  it("treats a missing workspace as none", () => {
    expect(parseAgentRequest("?request=req_1&name=a")?.projectId).toBeNull();
  });
});

describe("draftForRequest", () => {
  it("uses the purpose as the description, cut to what a description may be", () => {
    expect(draftForRequest({ purpose: "  Sorts incoming tickets  " })).toEqual({ ...emptyDraft(), description: "Sorts incoming tickets" });
    expect(draftForRequest({ purpose: "x".repeat(900) }).description).toHaveLength(500);
  });
});

describe("draftsEqual", () => {
  const base = { ...emptyDraft(), description: "Answers billing questions", instructions: "Be brief.", tools: ["calculator", "date"] };
  it("treats the same settings as equal whatever the order of tools and targets, and ignores surrounding spaces", () => {
    expect(draftsEqual(base, { ...base, tools: ["date", "calculator"], instructions: " Be brief. " })).toBe(true);
  });
  it("sees a changed setting, and treats an emptied number box (NaN) like the default", () => {
    expect(draftsEqual(base, { ...base, instructions: "Be longer." })).toBe(false);
    expect(draftsEqual(base, { ...base, max_tokens: 100 })).toBe(false);
    expect(draftsEqual(base, { ...base, temperature: Number.NaN })).toBe(true);
  });
});
