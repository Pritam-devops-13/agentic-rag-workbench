"use client";

import { useState } from "react";

import type { RegistryAgentDetail } from "@/lib/types";

import { AgentConfigList } from "./agent-studio-sections";
import { TryPanel } from "./try-panel";

type Props = {
  /** The saved agent (a new agent has no playground until it is saved). */
  detail: RegistryAgentDetail;
  /** Whether the person may run versions other than the live one (an administrator, for the organization's own agent). */
  canTryVersions: boolean;
  tryChoice: string;
  onTryChoice: (choice: string) => void;
  /** The form can change: say that a change is not tested until it is saved as a version. */
  editing: boolean;
};

/** Ask the saved agent a question (the real run, not saved to the conversation history), or read how the saved version is
 *  configured. */
export function StudioPlayground({ detail, canTryVersions, tryChoice, onTryChoice, editing }: Props) {
  const [tab, setTab] = useState<"conversation" | "configuration">("conversation");
  return (
    <aside className="studio-playground" aria-label="Test playground">
      <header className="studio-playground__head"><h2>Test playground</h2></header>
      <div className="studio-tabs studio-tabs--small" role="tablist" aria-label="Playground">
        <button role="tab" id="playground-tab-conversation" aria-selected={tab === "conversation"} aria-controls="playground-panel" onClick={() => setTab("conversation")}>Conversation</button>
        <button role="tab" id="playground-tab-configuration" aria-selected={tab === "configuration"} aria-controls="playground-panel" onClick={() => setTab("configuration")}>Configuration</button>
      </div>
      <div id="playground-panel" role="tabpanel" aria-labelledby={`playground-tab-${tab}`} className="studio-playground__body">
        {tab === "conversation" ? (
          <TryPanel key={detail.name} name={detail.name} versions={canTryVersions ? detail.versions : []} choice={tryChoice} onChoice={onTryChoice} />
        ) : (
          <div className="studio-config">
            <p className="muted">The live version, v{detail.version}.</p>
            <AgentConfigList detail={detail} />
          </div>
        )}
      </div>
      {editing && <p className="studio-playground__note muted">A change in the form is not tested until you save it as a version.</p>}
    </aside>
  );
}
