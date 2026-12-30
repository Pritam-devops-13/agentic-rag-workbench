"use client";

import { ArrowUpRight, Bot, Calculator, CalendarClock, Search, Star } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";

import { agentIcon, agentTags, agentTint, updatedLabel, visibleTags, type AgentIconKey, type AgentLayout } from "@/lib/agent-library";
import type { RegistryAgent } from "@/lib/types";

import { AgentCardMenu } from "./agent-card-menu";

const ICONS: Record<AgentIconKey, typeof Bot> = { calculator: Calculator, date: CalendarClock, lookup: Search, bot: Bot };

/** One agent in the library, as a card or as a row. The whole card opens it (a link); the star and the "..." menu sit on top of
 *  it. Which actions the menu offers depends on whether this person may change agents. */
export function AgentCard({ agent, canManage, starred, onToggleStar, layout = "grid", preview = false }: {
  agent: RegistryAgent;
  canManage: boolean;
  starred: boolean;
  onToggleStar: (name: string) => void;
  layout?: AgentLayout;
  /** How the agent will look in the library, shown while it is being written: nothing in it can be clicked. */
  preview?: boolean;
}) {
  const href = `/app/agents/library/${encodeURIComponent(agent.name)}`;
  const staging = agent.staging_version ?? null;
  const Icon = ICONS[agentIcon(agent)];
  const { shown, more } = visibleTags(agentTags(agent));
  const updated = updatedLabel(agent.updated_at);
  return (
    <li className={`agent-card agent-card--${layout}`}>
      <Wrapper className="agent-card__open" href={href} aria-label={preview ? undefined : `Open ${agent.name}`} preview={preview}>
        <span className={`agent-card__tile agent-tint--${agentTint(agent.name)}`} aria-hidden="true"><Icon size={22} /></span>
        <span className="agent-card__body">
          <span className="agent-card__title">
            <strong>{agent.name}</strong>
            {preview ? <span className="agent-status agent-status--preview">Not saved yet</span> : <span className="agent-status agent-status--live"><i aria-hidden="true" />Live</span>}
            {!preview && staging !== null && <span className="agent-status agent-status--waiting" title={`Version ${staging} is waiting on staging`}>Update waiting</span>}
          </span>
          <span className="agent-card__description" title={agent.description}>{agent.description}</span>
          {shown.length > 0 && (
            <span className="agent-card__tags">
              {shown.map((tag, index) => <span key={`${tag}-${index}`} className={`agent-tag${tag === "Platform" && agent.source === "platform" && index === 0 ? " agent-tag--muted" : ""}`}>{tag}</span>)}
              {more > 0 && <span className="agent-tag agent-tag--muted">+{more}</span>}
            </span>
          )}
        </span>
        <span className="agent-card__foot">
          <span className="agent-card__updated">{preview ? "Preview" : updated}</span>
          {!preview && <span className="agent-card__view">View details <ArrowUpRight size={14} aria-hidden="true" /></span>}
        </span>
      </Wrapper>
      {!preview && (
        <div className="agent-card__controls">
          <button type="button" className={`icon-button agent-star${starred ? " is-starred" : ""}`} aria-pressed={starred} aria-label={`${starred ? "Unstar" : "Star"} ${agent.name}`} title="Starred on this device" onClick={() => onToggleStar(agent.name)}>
            <Star size={18} aria-hidden="true" fill={starred ? "currentColor" : "none"} />
          </button>
          <AgentCardMenu agent={agent} canManage={canManage} />
        </div>
      )}
    </li>
  );
}

/** The card's surface: a link to the agent, or a plain box while the agent is only a preview. */
function Wrapper({ preview, href, className, children, ...rest }: { preview: boolean; href: string; className: string; children: ReactNode; "aria-label"?: string }) {
  return preview ? <div className={className}>{children}</div> : <Link className={className} href={href} {...rest}>{children}</Link>;
}
