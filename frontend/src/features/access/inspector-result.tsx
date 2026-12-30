"use client";

import { useMemo } from "react";

import { Button } from "@/components/ui/button";
import { InspectorCard, type Change } from "@/features/access/inspector-card";
import { StagedRoleSelect } from "@/features/access/role-select";
import { groupRoles, groupRolesText, legacyNote, organizationCardVisible, pageCount, reachSentence, type InspectorResult, type ScreenState, type Who } from "@/lib/access-inspector";
import type { AccessMatrixSnapshot } from "@/lib/access-matrix";

type Props = {
  result: InspectorResult;
  snapshot: AccessMatrixSnapshot;
  state: ScreenState;
  pending: boolean;
  busy: string[];
  onState: (change: Partial<ScreenState>) => void;
  onChange: Change;
  /** Add a person or group named on this card (a group of the person, a member of the group) to the people on show. */
  onOpen?: (who: Who) => void;
  /** Show everything: permissions, full sources, every collection row, the organization-wide part and each group's roles. */
  detailed?: boolean;
};

/** What the server says about one person or group: one sentence, the groups, then a card per workspace. */
export function InspectorResultView({ result, snapshot, state, pending, busy, onState, onChange, onOpen, detailed = false }: Props) {
  const open = (who: Who) => (onOpen ? onOpen(who) : onState({ who: [who] }));
  const { subject, summary } = result;
  const pages = pageCount(result);
  const showHidden = state.scope === "selected";
  const only = state.projects.length === 1 ? state.projects[0] : null;
  const filteredProjects = state.projects.filter((id) => id !== "organization");
  const groups = useMemo(() => groupRoles(snapshot, result.groups), [snapshot, result.groups]);
  const rolesReady = snapshot.generated_at !== "";
  const visibleItems = detailed ? result.items : result.items.filter(organizationCardVisible);
  const legacy = detailed ? null : legacyNote(result.items);
  const groupsWithRoles = groups.filter((group) => group.roles.length > 0);
  const nameOf = (id: string) => snapshot.projects.find((project) => project.id === id)?.name ?? (rolesReady ? id : "…");
  const filterText = [
    filteredProjects.length ? `${filteredProjects.length} of ${summary.workspaces_total} workspaces` : null,
    state.projects.includes("organization") ? "Organization-wide" : null
  ].filter(Boolean).join(" and ");

  return (
    <section className="ao-result" aria-label={`Access of ${subject.name}`} aria-busy={pending || undefined} data-pending={pending || undefined}>
      <header className="ao-result__head">
        <div className="ao-result__who">
          <h2>{subject.name}</h2>
          {subject.email && <span className="muted">{subject.email}</span>}
        </div>
        <p className="ao-result__sentence">{reachSentence(result)}</p>
        {state.projects.length > 0 && (
          <p className="ao-result__scope">Showing {filterText}. <button type="button" className="link-button" onClick={() => onState({ projects: [] })}>Show all</button></p>
        )}
      </header>

      {subject.kind === "person" && groups.length > 0 && (
        <div className="ao-ties"><span id="ao-groups">Groups</span>
          <ul className="ao-groups" aria-labelledby="ao-groups">
            {groups.map((group) => (
              <li key={group.id}>
                <button type="button" className="ao-chip ao-chip--link" onClick={() => open({ kind: "group", id: group.id })}>{group.name}</button>
                {detailed
                  ? <span className="muted">{rolesReady ? groupRolesText(group) : "Loading roles…"}</span>
                  : rolesReady && group.roles.length > 0 && <span className="muted">{group.roles.map((item) => `${item.role} on ${item.workspace}`).join(", ")}</span>}
              </li>
            ))}
          </ul>
          {detailed ? null : !rolesReady ? <span className="muted">Loading roles…</span> : groupsWithRoles.length === 0 ? <span className="muted">(no workspace roles)</span> : null}
        </div>
      )}
      {legacy && <p className="muted ao-legacy-note">{legacy}</p>}
      {subject.kind === "group" && (
        <div className="ao-ties"><span id="ao-members">Members</span>
          {result.members.length ? <ul className="ao-chips" aria-labelledby="ao-members">{result.members.map((member) => <li key={member.id}><button type="button" className="ao-chip ao-chip--link" onClick={() => open({ kind: "person", id: member.id })}>{member.name}</button></li>)}</ul> : <span className="muted">No members yet.</span>}
        </div>
      )}

      {visibleItems.length ? (
        <div className="ao-cards">
          {visibleItems.map((item) => (
            <InspectorCard key={item.id} item={item} snapshot={snapshot} subjectName={subject.name} onlyThis={only === item.id} startOpen={detailed ? result.items.length === 1 || state.projects.includes(item.id) : state.projects.includes(item.id)} detailed={detailed} showHidden={showHidden} busy={busy} onDrill={(id) => onState({ projects: [id] })} onChange={onChange} />
          ))}
        </div>
      ) : state.q.trim() ? (
        <div className="ao-empty">
          <p>No workspaces match “{state.q.trim()}”.</p>
          <Button variant="secondary" onClick={() => onState({ q: "" })}>Clear search</Button>
        </div>
      ) : filteredProjects.length > 0 ? (
        <div className="ao-empty">
          <p>{subject.name} has no access to {filteredProjects.map(nameOf).join(", ")}. Give a role below.</p>
          <ul className="ao-stubs">
            {filteredProjects.map((id) => (
              <li key={id}>
                <span className="ao-stubs__name">{nameOf(id)}</span>
                {snapshot.roles.project.length === 0 ? <span className="muted">Loading roles…</span> : <StagedRoleSelect label={`Role of ${subject.name} on workspace ${nameOf(id)}`} options={snapshot.roles.project} value={null} noneLabel="No direct role" busy={busy.includes(`project:${id}`)} onSave={(role) => onChange({ kind: "project", id }, role, `${subject.name} on ${nameOf(id)}`)} />}
              </li>
            ))}
          </ul>
          <Button variant="ghost" onClick={() => onState({ projects: [] })}>Clear the workspace filter</Button>
        </div>
      ) : (
        <div className="ao-empty">
          <p>Nothing to show yet. Turn on “Show everything” to list the workspaces and give a role.</p>
          <Button variant="secondary" onClick={() => onState({ scope: "selected" })}>Show everything</Button>
        </div>
      )}

      {pages > 1 && (
        <nav className="ao-pager" aria-label="Pages">
          <Button variant="secondary" disabled={result.page <= 1 || pending} onClick={() => onState({ page: result.page - 1 })}>Previous</Button>
          <span>Page {result.page} of {pages}</span>
          <Button variant="secondary" disabled={result.page >= pages || pending} onClick={() => onState({ page: result.page + 1 })}>Next</Button>
        </nav>
      )}
    </section>
  );
}
