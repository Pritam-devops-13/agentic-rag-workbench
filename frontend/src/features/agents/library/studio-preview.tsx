"use client";

import { Check } from "lucide-react";

import { buildChecklist, checklistSummary, type ChecklistItem } from "@/lib/agent-checklist";
import type { DraftErrors } from "@/lib/agent-draft";
import type { AgentDraft, RegistryAgent } from "@/lib/types";

import { AgentCard } from "./agent-card";

type Props = {
  /** Customizing a platform agent: the name is the platform's and the rest is inherited. */
  customizing: boolean;
  nameRequired: boolean;
  name: string;
  draft: AgentDraft;
  errors: DraftErrors;
  workspaceId: string;
  workspaceName: string | null;
};

const noop = () => undefined;

/** The right-hand column for an agent that does not exist yet: how its card will look in the library as the form changes, and what
 *  is left before it can be saved. A new agent has nothing to test until it is saved. */
export function StudioPreview({ customizing, nameRequired, name, draft, errors, workspaceId, workspaceName }: Props) {
  const agent: RegistryAgent = {
    name: name.trim() || "new-agent",
    description: draft.description.trim() || "Your description appears here.",
    version: 1,
    handoff_mode: draft.handoff_mode,
    handoffs: draft.handoffs,
    tools: draft.tools,
    model: draft.model,
    source: "organization",
    model_id: null,
    project_id: workspaceId || null,
    project_name: workspaceName,
    updated_at: null
  };
  const items = buildChecklist({ nameRequired, name, workspaceChosen: Boolean(workspaceId), draft, errors });
  return (
    <aside className="studio-side" aria-label="Preview and checklist">
      <section className="studio-side__card" aria-label="Preview">
        <header><h2>Preview</h2><p className="muted">How it will look in the agent library.</p></header>
        <ul className="agent-cards agent-cards--preview">
          <AgentCard agent={agent} canManage={false} starred={false} onToggleStar={noop} preview />
        </ul>
      </section>
      <section className="studio-side__card" aria-label="Before you save">
        <header><h2>Before you save</h2><p className="muted" role="status">{checklistSummary(items)}</p></header>
        <ul className="studio-checklist">{items.map((item) => <ChecklistRow key={item.key} item={item} />)}</ul>
        {customizing && <p className="studio-side__note muted">Everything you do not change is inherited from the platform agent.</p>}
      </section>
      <p className="studio-side__note muted">You can test it here once it is saved.</p>
    </aside>
  );
}

function ChecklistRow({ item }: { item: ChecklistItem }) {
  const state = item.state === "done" ? "Done" : item.state === "todo" ? "To do" : "Optional";
  return (
    <li className={`studio-checklist__item studio-checklist__item--${item.state}`}>
      <span className="studio-checklist__mark" aria-hidden="true">{item.state === "done" ? <Check size={13} /> : null}</span>
      <span><span>{item.label}</span>{item.hint && <small className="muted">{item.hint}</small>}<span className="sr-only"> ({state})</span></span>
    </li>
  );
}
