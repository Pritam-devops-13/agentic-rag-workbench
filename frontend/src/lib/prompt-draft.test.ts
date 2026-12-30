import { describe, expect, it } from "vitest";

import { emptyPromptDraft, normalizePromptDraft, validatePromptDraft, variablesIn } from "./prompt-draft";

const GOOD = { template: "Summarize {{ text }}.", description: "Summaries" };

describe("validatePromptDraft", () => {
  it("accepts a good template, new or as a new version", () => {
    expect(validatePromptDraft("summary", GOOD)).toEqual({});
    expect(validatePromptDraft(null, GOOD)).toEqual({});
  });

  it("allows underscores in a name, as the seeded templates have", () => {
    expect(validatePromptDraft("qa_variant", GOOD).name).toBeUndefined();
  });

  it("refuses names the API would", () => {
    for (const bad of ["", "a", "Summary", "1summary", "with space", "x".repeat(64)]) {
      expect(validatePromptDraft(bad, GOOD).name, bad).toMatch(/2 to 63 characters/);
    }
    for (const reserved of ["options", "agent_step", "agent_anything"]) expect(validatePromptDraft(reserved, GOOD).name).toMatch(/reserved/);
  });

  it("does not ask for a name when the template already has one", () => {
    expect(validatePromptDraft(null, GOOD).name).toBeUndefined();
  });

  it("wants some text, within the limit", () => {
    expect(validatePromptDraft("summary", { ...GOOD, template: "  \n " }).template).toBe("Write the template text.");
    expect(validatePromptDraft("summary", { ...GOOD, template: "x".repeat(11) }, { template_chars: 10, description_chars: 200, templates_per_organization: 5 }).template).toMatch(/under 10/);
  });

  it("keeps the description short", () => {
    expect(validatePromptDraft("summary", { ...GOOD, description: "d".repeat(201) }).description).toMatch(/under 200/);
    expect(validatePromptDraft("summary", { ...GOOD, description: "" }).description).toBeUndefined();
  });
});

describe("variablesIn", () => {
  it("lists each variable once, sorted, as the server counts them", () => {
    expect(variablesIn("Hi {{ name }}, {{ topic }} and {{name}} again, {{ topic }}")).toEqual(["name", "topic"]);
  });

  it("reads the old single-brace form too, and ignores what is not a variable", () => {
    expect(variablesIn("{text} and {{ style }} but not {{ 1 + 2 }} or {% if x %}")).toEqual(["style", "text"]);
    expect(variablesIn("no variables here")).toEqual([]);
  });
});

describe("drafts", () => {
  it("starts empty", () => {
    expect(emptyPromptDraft()).toEqual({ template: "", description: "" });
  });

  it("trims what is sent", () => {
    expect(normalizePromptDraft({ template: "  Hello {{ x }}\n", description: " d " })).toEqual({ template: "Hello {{ x }}", description: "d" });
  });
});
