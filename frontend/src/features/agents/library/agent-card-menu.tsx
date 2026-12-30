"use client";

import { MoreHorizontal, Pencil, CopyPlus } from "lucide-react";
import Link from "next/link";
import { useEffect, useId, useRef, useState } from "react";

import type { RegistryAgent } from "@/lib/types";

/** The "..." menu of a card: customize or edit it. Only administrators get one. Closes on Escape, on a click elsewhere
 *  and when the item is used. */
export function AgentCardMenu({ agent, canManage }: { agent: RegistryAgent; canManage: boolean }) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const menuId = useId();
  const href = `/app/agents/library/${encodeURIComponent(agent.name)}`;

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

  if (!canManage) return null;

  return (
    <div className="agent-menu" ref={root} onKeyDown={onKeyDown}>
      <button ref={trigger} type="button" className="icon-button agent-menu__trigger" aria-haspopup="menu" aria-expanded={open} aria-controls={open ? menuId : undefined} aria-label={`More actions for ${agent.name}`} onClick={() => setOpen((value) => !value)}>
        <MoreHorizontal size={18} aria-hidden="true" />
      </button>
      {open && (
        <div className="agent-menu__list" role="menu" id={menuId} aria-label={`Actions for ${agent.name}`}>
          {agent.source === "platform"
            ? <Link role="menuitem" href={`/app/agents/new?from=${encodeURIComponent(agent.name)}`} onClick={() => close(false)}><CopyPlus size={15} aria-hidden="true" /> Customize</Link>
            : <Link role="menuitem" href={href} onClick={() => close(false)}><Pencil size={15} aria-hidden="true" /> Edit</Link>}
        </div>
      )}
    </div>
  );
}
