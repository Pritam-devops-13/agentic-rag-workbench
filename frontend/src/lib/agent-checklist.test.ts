import { describe, expect, it } from "vitest";

import { buildChecklist, checklistSummary } from "./agent-checklist";
import { emptyDraft } from "./agent-draft";

const ready = { ...emptyDraft(), description: "Answers questions about billing", instructions: "Be helpful.", tools: ["calculator"] };
const states = (items: ReturnType<typeof buildChecklist>) => Object.fromEntries(items.map((item) => [item.key, item.state]));

describe("buildChecklist", () => {
  it("lists what a new agent needs, all done once it is valid", () => {
    const items = buildChecklist({ nameRequired: true, name: "billing", workspaceChosen: true, draft: ready, errors: {} });
    expect(items.map((item) => item.key)).toEqual(["name", "workspace", "description", "instructions", "tools"]);
    expect(states(items)).toEqual({ name: "done", workspace: "done", description: "done", instructions: "done", tools: "done" });
    expect(checklistSummary(items)).toBe("Ready to save");
  });

  it("marks what is still missing, using the same problems the form refuses", () => {
    const items = buildChecklist({ nameRequired: true, name: "", workspaceChosen: false, draft: emptyDraft(), errors: { name: "Use a name.", description: "Too short.", instructions: "Write some." } });
    expect(states(items)).toEqual({ name: "todo", workspace: "todo", description: "todo", instructions: "todo", tools: "neutral" });
    expect(checklistSummary(items)).toBe("4 things left");
  });

  it("counts a bad name as still to do even when something is typed", () => {
    const items = buildChecklist({ nameRequired: true, name: "Bad Name", workspaceChosen: true, draft: ready, errors: { name: "Lowercase only." } });
    expect(states(items).name).toBe("todo");
    expect(checklistSummary(items)).toBe("1 thing left");
  });

  it("has no name item for a copy of a platform agent, and no tools is neutral rather than a problem", () => {
    const items = buildChecklist({ nameRequired: false, name: "support", workspaceChosen: true, draft: { ...ready, tools: [] }, errors: {} });
    expect(items.map((item) => item.key)).not.toContain("name");
    expect(items.find((item) => item.key === "tools")).toMatchObject({ state: "neutral", hint: "It answers from what it knows." });
    expect(checklistSummary(items)).toBe("Ready to save");
  });

  it("asks who it hands off to only when it may hand off", () => {
    const handing = { ...ready, handoff_mode: "model" as const };
    expect(buildChecklist({ nameRequired: false, name: "x", workspaceChosen: true, draft: handing, errors: { handoffs: "Pick one." } }).find((item) => item.key === "handoffs")?.state).toBe("todo");
    expect(buildChecklist({ nameRequired: false, name: "x", workspaceChosen: true, draft: ready, errors: {} }).map((item) => item.key)).not.toContain("handoffs");
  });
});
