import { describe, expect, it } from "vitest";

import { answeredBy, promptsUsed } from "./agent-run";

describe("answeredBy", () => {
  it("names each agent that answered with the version it ran, in order", () => {
    expect(answeredBy({ agent_chain: ["front", "billing"], agent_versions: { front: 2, billing: 3 } })).toBe("front v2 → billing v3");
  });

  it("leaves out a version it was not told", () => {
    expect(answeredBy({ agent_chain: ["front", "billing"], agent_versions: { front: 2 } })).toBe("front v2 → billing");
    expect(answeredBy({ agent_chain: ["front"] })).toBe("front");
  });

  it("is null for a run with no library agent in it", () => {
    expect(answeredBy({})).toBeNull();
    expect(answeredBy({ agent_chain: [] })).toBeNull();
    expect(answeredBy({ agent_chain: null })).toBeNull();
  });
});

describe("promptsUsed", () => {
  it("lists the prompts by name, in a fixed order", () => {
    expect(promptsUsed({ prompt_versions: { agent_supervisor_select: "v1", agent_step: "v2" } })).toBe("agent_step v2, agent_supervisor_select v1");
  });

  it("is null when no prompt is known", () => {
    expect(promptsUsed({})).toBeNull();
    expect(promptsUsed({ prompt_versions: {} })).toBeNull();
    expect(promptsUsed({ prompt_versions: null })).toBeNull();
  });
});
