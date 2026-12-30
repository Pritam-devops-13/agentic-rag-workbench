"use client";

import { ChevronDown, ChevronRight, Info } from "lucide-react";
import { useState } from "react";

import { canText, collectionDiffers, collectionsSummary, indirectText, shortSources, sourceText, sourcesText, type InspectorCollection, type InspectorItem } from "@/lib/access-inspector";
import { roleLabel, type AccessMatrixSnapshot } from "@/lib/access-matrix";

import { StagedRoleSelect } from "./role-select";

/** Change the subject's direct role on a workspace. Collections have no roles of their own, so there is no such call for them. */
export type Change = (resource: { kind: "project"; id: string }, role: string | null, summary: string) => Promise<boolean>;

type Props = {
  item: InspectorItem;
  snapshot: AccessMatrixSnapshot;
  subjectName: string;
  /** The workspace the filter is narrowed to, if it is exactly this one: its name is then not a link. */
  onlyThis: boolean;
  /** Open at the start: the only item, or the one the filter chose. */
  startOpen: boolean;
  showHidden: boolean;
  busy: string[];
  onDrill: (id: string) => void;
  onChange: Change;
  /** The full wording: permissions, every source, every collection row. Off: the compact card. */
  detailed?: boolean;
};

const chipClass = (role: string | null) => (role ? "ao-role" : "ao-role ao-role--none");

/** One workspace (or the organization-wide part): its role, what it allows, where that comes from, and its collections
 *  (information only: a collection is reached through its workspace). */
export function InspectorCard({ item, snapshot, subjectName, onlyThis, startOpen, showHidden, busy, onDrill, onChange, detailed = false }: Props) {
  const [toggled, setToggled] = useState<boolean | null>(null);
  const open = toggled ?? startOpen;
  const project = item.kind === "project";
  const collections = item.collections.filter((collection) => showHidden || collection.has_access);
  const bodyId = `ao-card-${item.id}`;

  return (
    <article className="ao-card" aria-label={item.name}>
      <header className="ao-card__head">
        <button type="button" className="icon-button" aria-expanded={open} aria-controls={bodyId} aria-label={`${open ? "Collapse" : "Expand"} ${item.name}`} onClick={() => setToggled(!open)}>
          {open ? <ChevronDown size={18} aria-hidden="true" /> : <ChevronRight size={18} aria-hidden="true" />}
        </button>
        <h3>{onlyThis ? item.name : <button type="button" className="link-button" onClick={() => onDrill(item.id)}>{item.name}</button>}</h3>
        <span className={chipClass(item.role)} title={item.has_access && item.can.length > 0 ? canText(item.can) : undefined} aria-label={`${roleName(item, project, snapshot)}${item.has_access && item.can.length > 0 ? `. ${canText(item.can)}` : ""}`}>{roleName(item, project, snapshot)}</span>
        {detailed && item.has_access && item.can.length > 0 && <small>{canText(item.can)}</small>}
        {item.sources.length > 0 && <small>{detailed ? sourcesText(item.sources) : shortSources(item.sources)}</small>}
        {project && <DirectRole label={`Role of ${subjectName} on workspace ${item.name}`} roles={snapshot.roles.project} item={item} busy={busy.includes(`project:${item.id}`)} detailed={detailed} onSave={(role) => onChange({ kind: "project", id: item.id }, role, `${subjectName} on ${item.name}`)} />}
      </header>
      {!detailed && !open && <p className="ao-card__summary">{collectionsSummary(item, collections)}</p>}
      {open && (
        <div id={bodyId} className="ao-card__body">
          {!detailed && <p className="ao-card__summary">{collectionsSummary(item, collections)}</p>}
          {collections.length > 0 ? (
            <ul className="ao-colls" aria-label={`Folders in ${item.name}`}>
              {collections.map((collection) => (
                <CollectionRow key={collection.id} collection={collection} differs={detailed || !project || collectionDiffers(collection, item)} detailed={detailed} workspaceAccess={project} onlyThis={onlyThis} legacy={!project} onDrill={() => onDrill(item.id)} />
              ))}
            </ul>
          ) : item.collections.length ? <p className="muted">Folders without access are hidden.</p> : detailed ? <p className="muted">No folders here.</p> : null}
          {item.collections_total > item.collections.length && <p className="muted">Showing {item.collections.length} of {item.collections_total} folders.</p>}
        </div>
      )}
    </article>
  );
}

function CollectionRow({ collection, differs, detailed, workspaceAccess, onlyThis, legacy, onDrill }: { collection: InspectorCollection; differs: boolean; detailed: boolean; workspaceAccess: boolean; onlyThis: boolean; legacy: boolean; onDrill: () => void }) {
  return (
    <li className="ao-coll">
      <span className="ao-coll__name">{onlyThis ? collection.name : <button type="button" className="link-button" onClick={onDrill}>{collection.name}</button>}</span>
      {differs && (
        <>
          <span className={chipClass(collection.has_access ? "yes" : null)} title={collection.has_access && collection.can.length > 0 ? canText(collection.can) : undefined}>{collection.has_access ? "Has access" : "No access"}</span>
          {detailed && collection.has_access && collection.can.length > 0 && <small>{canText(collection.can)}</small>}
          {collection.sources.length > 0 && <small>{detailed ? sourcesText(collection.sources) : collection.sources.map(sourceText).join(" · ")}</small>}
          {detailed
            ? <small>{legacy ? "Not in a workspace (legacy). An administrator moves it into one." : collection.has_access ? "Reaches this through the workspace" : "Not reached through the workspace"}</small>
            : (legacy ? <small>An administrator moves it into a workspace.</small> : !collection.has_access && workspaceAccess ? <small>Not reached through the workspace</small> : null)}
        </>
      )}
    </li>
  );
}

/** The DIRECT role, the only one that can be changed here. The choice is staged and sent with Save. Where else the access comes from is a tooltip. */
function DirectRole({ label, roles, item, busy, detailed, onSave }: { label: string; roles: Array<{ key: string; label: string }>; item: { direct_role: string | null; sources: InspectorItem["sources"] }; busy: boolean; detailed: boolean; onSave: (role: string | null) => Promise<boolean> }) {
  const through = indirectText(item.sources);
  const hint = through ? `Granted through ${through}; a direct role adds to it` : undefined;
  return (
    <span className="ao-direct">
      {roles.length === 0 ? <span className="muted">Loading roles…</span> : <StagedRoleSelect label={label} options={roles} value={item.direct_role} noneLabel="No direct role" busy={busy} hint={detailed ? undefined : hint} onSave={onSave} />}
      {hint && (detailed ? <small>{hint}</small> : <span className="ao-info" title={hint} aria-hidden="true"><Info size={15} /></span>)}
    </span>
  );
}

function roleName(item: InspectorItem, project: boolean, snapshot: AccessMatrixSnapshot): string {
  return item.role ? (project ? roleLabel(snapshot, "project", item.role) : item.role) : project ? "No workspace role" : "No organization role";
}
