"use client";

import { Check, ChevronDown, Search, X } from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState } from "react";

import { ORGANIZATION_ID } from "@/lib/access-overview";
import { MAX_WHO, whoKey, type Who } from "@/lib/access-inspector";
import type { AccessDirectory } from "@/hooks/use-access-directory";
import { snapshotLoaded, type AccessMatrixSnapshot } from "@/lib/access-matrix";

type Option = { key: string; who: Who; label: string; sub: string | null };

/** People and groups as one flat list, people first. */
function optionsOf(directory: AccessDirectory): Option[] {
  return [
    ...directory.people.map((person): Option => ({ key: `person:${person.id}`, who: { kind: "person", id: person.id }, label: person.name || person.email, sub: person.name ? person.email : null })),
    ...directory.groups.map((group): Option => ({ key: `group:${group.id}`, who: { kind: "group", id: group.id }, label: group.name, sub: "Group" }))
  ];
}

/** Who to look at: a button showing the choice, with a list (own search) of people and groups, each with a checkbox. Several can be
 *  ticked, one after another (at most MAX_WHO): the list stays open while ticking and closes with Done, Escape or a click elsewhere.
 *  Each ticked person or group gets its own card below. */
export function WhoPicker({ directory, selected, onChange }: { directory: AccessDirectory; selected: Who[]; onChange: (who: Who[]) => void }) {
  const id = useId();
  const options = useMemo(() => optionsOf(directory), [directory]);
  const [open, setOpen] = useState(false);
  const [find, setFind] = useState("");
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const chosenKeys = selected.map(whoKey);
  const labelOf = (who: Who) => options.find((option) => option.key === whoKey(who))?.label ?? who.id;
  const needle = find.trim().toLowerCase();
  const shown = options.filter((option) => !needle || `${option.label} ${option.sub ?? ""}`.toLowerCase().includes(needle));
  const people = shown.filter((option) => option.who.kind === "person");
  const groups = shown.filter((option) => option.who.kind === "group");
  const full = selected.length >= MAX_WHO;
  const summary = selected.length === 0 ? "Choose people or groups" : selected.length === 1 ? `${labelOf(selected[0])} (${selected[0].kind})` : `${selected.length} selected`;
  const names = selected.map(labelOf).join(", ");

  useEffect(() => {
    if (!open) return;
    const outside = (event: MouseEvent) => { if (!root.current?.contains(event.target as Node)) { setOpen(false); setFind(""); } };
    document.addEventListener("mousedown", outside);
    return () => document.removeEventListener("mousedown", outside);
  }, [open]);

  function close(returnFocus: boolean) {
    setOpen(false);
    setFind("");
    if (returnFocus) trigger.current?.focus();
  }

  function toggle(option: Option) {
    if (chosenKeys.includes(option.key)) onChange(selected.filter((who) => whoKey(who) !== option.key));
    else if (!full) onChange([...selected, option.who]);
  }

  /** Arrow keys move between the search box and the checkboxes. */
  function onKeyDown(event: React.KeyboardEvent) {
    if (event.key === "Escape" && open) { event.stopPropagation(); close(true); return; }
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    const items = [...(root.current?.querySelectorAll<HTMLElement>(".ao-pop input:not(:disabled)")) ?? []];
    if (!items.length) return;
    event.preventDefault();
    const at = items.indexOf(document.activeElement as HTMLElement);
    const next = event.key === "ArrowDown" ? (at + 1) % items.length : (at - 1 + items.length) % items.length;
    items[next]?.focus();
  }

  const row = (option: Option) => {
    const checked = chosenKeys.includes(option.key);
    return (
      <li key={option.key}>
        <label className="ao-option"><input type="checkbox" checked={checked} disabled={full && !checked} onChange={() => toggle(option)} /><span className="ao-option__label">{option.label}</span>{option.sub && <span className="ao-option__sub">{option.sub}</span>}</label>
      </li>
    );
  };

  return (
    <div className="ao-field ao-who" ref={root} onKeyDown={onKeyDown}>
      <span id={`${id}-label`}>Person or group</span>
      <div className="ao-who__box">
        <button ref={trigger} type="button" className="ao-trigger" aria-haspopup="dialog" aria-expanded={open} aria-labelledby={`${id}-label ${id}-value`} title={names || undefined} onClick={() => (open ? close(false) : setOpen(true))}>
          <span id={`${id}-value`} className={selected.length ? "" : "ao-trigger__placeholder"}>{summary}</span>
          <ChevronDown size={16} aria-hidden="true" />
        </button>
        {selected.length > 0 && <button type="button" className="ao-combo__clear ao-who__clear" aria-label="Clear people and groups" onClick={() => onChange([])}><X size={15} aria-hidden="true" /></button>}
      </div>
      {open && (
        <div className="ao-pop" role="dialog" aria-label="Choose people and groups">
          <div className="ao-combo ao-combo--small">
            <Search size={15} aria-hidden="true" />
            <input aria-label="Search people and groups" placeholder="Search people and groups" autoFocus autoComplete="off" value={find} onChange={(event) => setFind(event.target.value)} />
          </div>
          <p className="ao-pop__hint">Pick up to {MAX_WHO}; each gets its own card below{full ? ` (${MAX_WHO} chosen)` : ""}.</p>
          {shown.length === 0 && <p className="ao-pop__empty">{directory.loading ? "Loading people and groups…" : "No person or group matches."}</p>}
          {people.length > 0 && <><span className="ao-pop__head">People</span><ul className="ao-checks" aria-label="People">{people.map(row)}</ul></>}
          {groups.length > 0 && <><span className="ao-pop__head">Groups</span><ul className="ao-checks" aria-label="Groups">{groups.map(row)}</ul></>}
          <button type="button" className="button button--secondary ao-pop__done" onClick={() => close(true)}>Done</button>
        </div>
      )}
    </div>
  );
}

/** Which workspaces to look at: "All workspaces" until some are ticked, then a short count. The list has its own search. */
export function WorkspacePicker({ snapshot, selected, onChange }: { snapshot: AccessMatrixSnapshot; selected: string[]; onChange: (projects: string[]) => void }) {
  const ready = snapshotLoaded(snapshot);
  const id = useId();
  const [open, setOpen] = useState(false);
  const [find, setFind] = useState("");
  const root = useRef<HTMLDivElement>(null);
  const items = useMemo(() => [{ id: ORGANIZATION_ID, name: "Organization-wide" }, ...snapshot.projects], [snapshot.projects]);
  const needle = find.trim().toLowerCase();
  const shown = items.filter((item) => !needle || item.name.toLowerCase().includes(needle));
  const names = selected.map((item) => items.find((candidate) => candidate.id === item)?.name ?? item);
  const summary = selected.length === 0 ? "All workspaces" : selected.length === 1 ? names[0] : `${selected.length} of ${items.length} workspaces`;

  useEffect(() => {
    if (!open) return;
    const outside = (event: MouseEvent) => { if (!root.current?.contains(event.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", outside);
    return () => document.removeEventListener("mousedown", outside);
  }, [open]);

  // The list closes right after a choice; open it again to add another workspace.
  const toggle = (item: string) => { onChange(selected.includes(item) ? selected.filter((value) => value !== item) : [...selected, item]); setOpen(false); };

  return (
    <div className="ao-field ao-where" ref={root} onKeyDown={(event) => { if (event.key === "Escape" && open) { event.stopPropagation(); setOpen(false); } }}>
      <span id={`${id}-label`}>Workspaces</span>
      <button type="button" className="ao-trigger" aria-haspopup="dialog" aria-expanded={open} aria-labelledby={`${id}-label ${id}-value`} disabled={!ready} onClick={() => setOpen(!open)}>
        <span id={`${id}-value`}>{ready ? summary : "Loading workspaces…"}</span>
        <ChevronDown size={16} aria-hidden="true" />
      </button>
      {open && ready && (
        <div className="ao-pop" role="dialog" aria-label="Choose workspaces">
          <div className="ao-combo ao-combo--small">
            <Search size={15} aria-hidden="true" />
            <input aria-label="Search workspaces" placeholder="Search workspaces" value={find} onChange={(event) => setFind(event.target.value)} />
          </div>
          <button type="button" className={`ao-option ao-option--all${selected.length === 0 ? " is-active" : ""}`} onClick={() => { onChange([]); setOpen(false); }}>
            <span className="ao-option__label">All workspaces</span>{selected.length === 0 && <Check size={15} aria-hidden="true" />}
          </button>
          <ul className="ao-checks" aria-label="Workspaces">
            {shown.map((item) => (
              <li key={item.id}>
                <label className="ao-option"><input type="checkbox" checked={selected.includes(item.id)} onChange={() => toggle(item.id)} /><span className="ao-option__label">{item.name}</span></label>
              </li>
            ))}
            {shown.length === 0 && <li className="ao-pop__empty">No workspace matches.</li>}
          </ul>
        </div>
      )}
    </div>
  );
}
