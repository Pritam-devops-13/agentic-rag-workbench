"use client";

import { ArrowUpRight, CopyPlus, Eye, FileText, FilePlus2, MoreHorizontal, Trash2 } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";

import { promptTint, versionLine, visibleVariables, type PromptLayout } from "@/lib/prompt-library";
import type { PromptSummary } from "@/lib/types";

export type PromptAction = "open" | "customize" | "version" | "delete";

/** One template in the browse view, as a card or as a row. The whole card opens it; the "..." menu sits on top of it and offers
 *  what this person may do: everyone may open, an administrator may customize a platform template or version / delete the
 *  organization's own. */
export function PromptCard({ prompt, canManage, layout = "grid", onAction }: {
  prompt: PromptSummary;
  canManage: boolean;
  layout?: PromptLayout;
  onAction: (name: string, action: PromptAction) => void;
}) {
  const { shown, more } = visibleVariables(prompt.variables);
  const platform = prompt.source === "platform";
  return (
    <li className={`agent-card agent-card--${layout} prompt-card`}>
      <button type="button" className="agent-card__open prompt-card__open" aria-label={`Open ${prompt.name}`} onClick={() => onAction(prompt.name, "open")}>
        <span className={`agent-card__tile agent-tint--${promptTint(prompt.name)}`} aria-hidden="true"><FileText size={22} /></span>
        <span className="agent-card__body">
          <span className="agent-card__title"><strong>{prompt.name}</strong></span>
          <span className={`agent-card__description${prompt.description ? "" : " prompt-card__empty"}`} title={prompt.description || undefined}>{prompt.description || "No description"}</span>
          {shown.length > 0 && (
            <span className="agent-card__tags" aria-label="Variables">
              {shown.map((name) => <span key={name} className="agent-tag prompt-variable">{name}</span>)}
              {more > 0 && <span className="agent-tag agent-tag--muted">+{more}</span>}
            </span>
          )}
        </span>
        <span className="agent-card__foot">
          <span className="agent-card__updated">{versionLine(prompt)}</span>
          <span className={`agent-tag prompt-source${platform ? " agent-tag--muted" : ""}`}>{platform ? "Platform" : "Your organization"}</span>
          <span className="agent-card__view">View details <ArrowUpRight size={14} aria-hidden="true" /></span>
        </span>
      </button>
      <div className="agent-card__controls">
        <PromptCardMenu prompt={prompt} canManage={canManage} onAction={onAction} />
      </div>
    </li>
  );
}

/** The "..." menu of a card. Closes on Escape, on a click elsewhere and when an item is used; the arrow keys move between items. */
function PromptCardMenu({ prompt, canManage, onAction }: { prompt: PromptSummary; canManage: boolean; onAction: (name: string, action: PromptAction) => void }) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const menuId = useId();

  useEffect(() => {
    if (!open) return;
    const outside = (event: MouseEvent) => { if (!root.current?.contains(event.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", outside);
    return () => document.removeEventListener("mousedown", outside);
  }, [open]);

  useEffect(() => {
    if (open) root.current?.querySelector<HTMLElement>('[role="menuitem"]')?.focus();
  }, [open]);

  const close = (returnFocus: boolean) => {
    setOpen(false);
    if (returnFocus) trigger.current?.focus();
  };

  const onKeyDown = (event: React.KeyboardEvent) => {
    if (event.key === "Escape") { event.stopPropagation(); close(true); return; }
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    const items = [...(root.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? [])];
    if (!items.length) return;
    event.preventDefault();
    const at = items.indexOf(document.activeElement as HTMLElement);
    const next = event.key === "ArrowDown" ? (at + 1) % items.length : (at - 1 + items.length) % items.length;
    items[next]?.focus();
  };

  const choose = (action: PromptAction) => {
    close(false);
    onAction(prompt.name, action);
  };

  const platform = prompt.source === "platform";
  return (
    <div className="agent-menu" ref={root} onKeyDown={onKeyDown}>
      <button ref={trigger} type="button" className="icon-button agent-menu__trigger" aria-haspopup="menu" aria-expanded={open} aria-controls={open ? menuId : undefined} aria-label={`More actions for ${prompt.name}`} onClick={() => setOpen((value) => !value)}>
        <MoreHorizontal size={18} aria-hidden="true" />
      </button>
      {open && (
        <div className="agent-menu__list" role="menu" id={menuId} aria-label={`Actions for ${prompt.name}`}>
          <button role="menuitem" type="button" onClick={() => choose("open")}><Eye size={15} aria-hidden="true" /> Open</button>
          {canManage && platform && <button role="menuitem" type="button" onClick={() => choose("customize")}><CopyPlus size={15} aria-hidden="true" /> Customize</button>}
          {canManage && !platform && <button role="menuitem" type="button" onClick={() => choose("version")}><FilePlus2 size={15} aria-hidden="true" /> New version</button>}
          {canManage && !platform && <button role="menuitem" type="button" className="prompt-menu__danger" onClick={() => choose("delete")}><Trash2 size={15} aria-hidden="true" /> Delete</button>}
        </div>
      )}
    </div>
  );
}
