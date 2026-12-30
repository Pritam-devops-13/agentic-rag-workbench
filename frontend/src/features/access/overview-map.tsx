"use client";

import { Building2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { OverviewTable } from "@/features/access/overview-table";
import { isCompact, type Overview, type OverviewBox } from "@/lib/access-overview";

const plural = (count: number, one: string, many: string) => `${count} ${count === 1 ? one : many}`;

/** The organization on top, and under it one box for each workspace (plus what is organization-wide). Past a dozen
 *  workspaces the boxes become a table that can be searched and sorted. Counts come from direct roles and group
 *  membership only; Inspect opens Check access narrowed to that workspace. */
export function OverviewMap({ overview, truncated, onInspect }: { overview: Overview; truncated: boolean; onInspect: (id: string) => void }) {
  return (
    <div className="ao-map">
      <section className="ao-org" aria-label="Organization">
        <span className="ao-org__icon" aria-hidden="true"><Building2 size={20} /></span>
        <div>
          <strong>Organization</strong>
          <small>{plural(overview.people, "person", "people")} · {plural(overview.groups, "group", "groups")} · {plural(overview.workspaces, "workspace", "workspaces")}</small>
        </div>
      </section>
      {truncated && <p className="ao-banner" role="status">Showing the first {overview.people} people. Others in the organization are not counted here.</p>}
      {isCompact(overview) ? (
        <OverviewTable boxes={overview.boxes} onInspect={onInspect} />
      ) : (
        <ul className="ao-boxes" aria-label="Workspaces">
          {overview.boxes.map((box) => <li key={box.id}><WorkspaceBox box={box} onInspect={onInspect} /></li>)}
        </ul>
      )}
    </div>
  );
}

function WorkspaceBox({ box, onInspect }: { box: OverviewBox; onInspect: (id: string) => void }) {
  const organization = box.kind === "organization";
  return (
    <article className="ao-box" aria-label={box.name}>
      <h2>{box.name}</h2>
      <dl>
        {!organization && (
          <>
            <div><dt>People</dt><dd>{box.people}{box.viaGroups > 0 && <small>{box.viaGroups} via groups</small>}</dd></div>
            <div><dt>Groups</dt><dd>{box.groups}</dd></div>
          </>
        )}
        <div><dt>Folders</dt><dd>{box.collections}</dd></div>
      </dl>
      <Button variant="secondary" onClick={() => onInspect(box.id)} aria-label={`Inspect ${box.name}`}>Inspect</Button>
    </article>
  );
}
