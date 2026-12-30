import type { DraftErrors } from "@/lib/agent-draft";
import type { AgentDraft } from "@/lib/types";

/** "done": ready. "todo": still to do. "neutral": nothing is wrong, and nothing was chosen on purpose. */
export type ChecklistState = "done" | "todo" | "neutral";
export type ChecklistItem = { key: string; label: string; state: ChecklistState; hint?: string };

type Input = {
  /** A new agent is named here; the organization's copy of a platform agent keeps the platform's name. */
  nameRequired: boolean;
  name: string;
  workspaceChosen: boolean;
  draft: AgentDraft;
  /** The same problems the form enforces (validateDraft), so the list can never say ready when saving is refused. */
  errors: DraftErrors;
};

/** What is left before a new agent can be saved, in the order the form asks for it. */
export function buildChecklist({ nameRequired, name, workspaceChosen, draft, errors }: Input): ChecklistItem[] {
  const items: ChecklistItem[] = [];
  if (nameRequired) items.push({ key: "name", label: "A name", state: name.trim() && !errors.name ? "done" : "todo" });
  items.push({ key: "workspace", label: "A workspace to place it in", state: workspaceChosen ? "done" : "todo" });
  items.push({ key: "description", label: "A description of what it is for", state: errors.description ? "todo" : "done" });
  items.push({ key: "instructions", label: "Instructions to follow", state: errors.instructions ? "todo" : "done" });
  items.push(draft.tools.length
    ? { key: "tools", label: `${draft.tools.length} ${draft.tools.length === 1 ? "tool" : "tools"} it may use`, state: "done" }
    : { key: "tools", label: "No tools", state: "neutral", hint: "It answers from what it knows." });
  if (draft.handoff_mode !== "none") items.push({ key: "handoffs", label: "Who it hands off to", state: errors.handoffs ? "todo" : "done" });
  return items;
}

/** "Ready to save", or how many of the open items are left. */
export function checklistSummary(items: ChecklistItem[]): string {
  const left = items.filter((item) => item.state === "todo").length;
  return left === 0 ? "Ready to save" : left === 1 ? "1 thing left" : `${left} things left`;
}
