"use client";

import { ArrowUpRight, FolderOpen, Layers, Sparkles, Users, type LucideIcon } from "lucide-react";
import Link from "next/link";

import { agentTint } from "@/lib/agent-library";
import type { Workspace } from "@/lib/channels";

export type WorkspaceSection = "folders" | "members";

type Count = number | null | undefined;

/** The big number: "..." while it still loads, "-" when it could not be read, muted when there is nothing. */
function figure(count: Count): { text: string; state: "loading" | "unknown" | "zero" | "some"; spoken: string } {
  if (count === undefined) return { text: "…", state: "loading", spoken: "loading" };
  if (count === null) return { text: "-", state: "unknown", spoken: "unavailable" };
  return { text: String(count), state: count === 0 ? "zero" : "some", spoken: String(count) };
}

function Stat({ icon: Icon, count, one, many, what, name, href, onClick }: { icon: LucideIcon; count: Count; one: string; many: string; what: string; name: string; href?: string; onClick?: () => void }) {
  const shown = figure(count);
  const label = count === 1 ? one : many;
  const accessible = `${label}: ${shown.spoken}. Open the ${what} of ${name}.`;
  const body = (
    <>
      <span className="wsa-stat__icon" aria-hidden="true"><Icon size={16} /></span>
      <span className={`wsa-stat__count wsa-stat__count--${shown.state}`} aria-hidden="true">{shown.text}</span>
      <span className="wsa-stat__label" aria-hidden="true">{label}</span>
    </>
  );
  return href
    ? <Link className="wsa-stat" href={href} aria-label={accessible}>{body}</Link>
    : <button type="button" className="wsa-stat" aria-label={accessible} onClick={onClick}>{body}</button>;
}

/** One workspace in the grid. The open button covers the head of the card; the three counts beside it are shortcuts of their own
 *  (siblings, never nested), in this order: open, folders, agents, people. Counts come from what the page already loaded. */
export function WorkspaceCard({ workspace, collections, agents, members, onOpen }: { workspace: Workspace; collections: number; agents: number; members?: number | null; onOpen: (section?: WorkspaceSection) => void }) {
  return (
    <li className="wsa-card">
      <button type="button" className="wsa-card__open" aria-label={`Open workspace ${workspace.name}`} onClick={() => onOpen()}>
        <span className="wsa-card__top">
          <span className={`agent-card__tile wsa-tint--${agentTint(workspace.name) % 5}`} aria-hidden="true"><Layers size={22} /></span>
          <span className="wsa-card__view" aria-hidden="true">Open <ArrowUpRight size={16} /></span>
        </span>
        <span className="wsa-card__body">
          <strong>{workspace.name}</strong>
          <span className={`wsa-card__description${workspace.description ? "" : " wsa-card__description--empty"}`}>{workspace.description || "Add a description"}</span>
        </span>
      </button>
      <div className="wsa-stats">
        <Stat icon={FolderOpen} count={collections} one="Folder" many="Folders" what="folders" name={workspace.name} onClick={() => onOpen("folders")} />
        <Stat icon={Sparkles} count={agents} one="Agent" many="Agents" what="agents" name={workspace.name} href="/app/agents/library" />
        <Stat icon={Users} count={members} one="Person" many="People" what="members" name={workspace.name} onClick={() => onOpen("members")} />
      </div>
    </li>
  );
}
