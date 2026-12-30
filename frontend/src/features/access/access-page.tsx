"use client";

import { RefreshCw } from "lucide-react";
import { useMemo, useState } from "react";

import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { Skeleton } from "@/components/ui/skeleton";
import { GroupsPanel } from "@/features/access/groups-panel";
import { InvitationsPanel } from "@/features/access/invitations-panel";
import { PeopleTable } from "@/features/access/people-table";
import { useAccessMatrix } from "@/hooks/use-access-matrix";
import { useOrgAccess } from "@/hooks/use-org-access";
import { useOrgGroups } from "@/hooks/use-org-groups";
import { useOrgInvitations } from "@/hooks/use-org-invitations";
import { useWorkspaceUser } from "@/hooks/use-workspace-user";
import { pendingCount } from "@/lib/invitations";
import { columnFor, isWaiting, type WorkspaceColumn } from "@/lib/people-workspaces";

type Tab = "people" | "groups" | "invitations" | "waiting";

const WAITING_HINT = "These people can sign in and use Chat only. Give them a role in a workspace under Access overview or ask an owner to request them.";

export default function AccessPage() {
  const user = useWorkspaceUser();
  const access = useOrgAccess();
  const groups = useOrgGroups();
  const invites = useOrgInvitations();
  const pending = pendingCount(invites.invitations);
  const matrix = useAccessMatrix();
  const [tab, setTab] = useState<Tab>("people");
  const roles = access.model?.roles ?? [];
  // The workspace column is extra: while it loads, or if it fails, the table works without it.
  const column = useMemo<WorkspaceColumn>(() => columnFor(matrix.snapshot, matrix.loading), [matrix.snapshot, matrix.loading]);
  const waiting = useMemo(() => access.people.filter((person) => isWaiting(person, column)), [access.people, column]);
  // A role change or a removal changes where someone is: read the snapshot again, quietly.
  const then = (done: Promise<unknown>) => void done.finally(() => void matrix.refresh(true));

  return (
    <div className="page-stack access-page">
      <header className="page-heading">
        <div><h1>Members</h1><p>Change roles, organize groups and remove people from your organization.</p></div>
        <Button variant="secondary" onClick={() => void Promise.all([access.refresh(), groups.refresh(), invites.refresh(), matrix.refresh(true)])} disabled={access.loading || groups.loading} icon={<RefreshCw className={access.loading || groups.loading ? "spin" : ""} size={16} />}>Refresh</Button>
      </header>
      <div className="access-tabs" role="tablist" aria-label="Views">
        <button role="tab" aria-selected={tab === "people"} className={tab === "people" ? "is-active" : ""} onClick={() => setTab("people")}>People<span className="tab-count">{access.people.length}</span></button>
        <button role="tab" aria-selected={tab === "groups"} className={tab === "groups" ? "is-active" : ""} onClick={() => setTab("groups")}>Groups</button>
        <button role="tab" aria-selected={tab === "invitations"} className={tab === "invitations" ? "is-active" : ""} onClick={() => setTab("invitations")}>Invitations{pending > 0 && <span className="tab-count">{pending}</span>}</button>
        <button role="tab" aria-selected={tab === "waiting"} className={tab === "waiting" ? "is-active" : ""} onClick={() => setTab("waiting")}>Waiting for access{column.state === "ready" && <span className="tab-count">{waiting.length}</span>}</button>
      </div>
      {access.notice && <Notice tone={access.notice.tone} onDismiss={access.dismissNotice}>{access.notice.text}</Notice>}
      {groups.notice && <Notice tone={groups.notice.tone} onDismiss={groups.dismissNotice}>{groups.notice.text}</Notice>}
      {access.error && <Notice tone="error">{access.error}</Notice>}
      {groups.error && tab === "groups" && <Notice tone="error">{groups.error}</Notice>}
      {access.modelError && !access.error && <Notice tone="error">{`${access.modelError} Roles can be read but not changed until it loads.`}</Notice>}
      {access.loading && !access.people.length ? (
        <div className="document-skeletons">{[0, 1, 2].map((n) => <div className="document-skeleton" key={n}><Skeleton className="skeleton--square" /><span><Skeleton /><Skeleton className="skeleton--short" /></span></div>)}</div>
      ) : tab === "invitations" ? (
        <InvitationsPanel invites={invites} roles={roles} />
      ) : tab === "groups" ? (
        groups.error ? null : <GroupsPanel groups={groups.groups} people={access.people} busyId={groups.busy} onCreate={groups.create} onRename={groups.rename} onDelete={(group) => void groups.remove(group)} onAddMember={(group, person) => void groups.addMember(group, person)} onRemoveMember={(group, person) => void groups.removeMember(group, person)} />
      ) : tab === "waiting" ? (
        column.state === "loading" ? (
          <div className="document-skeletons"><div className="document-skeleton"><Skeleton className="skeleton--square" /><span><Skeleton /><Skeleton className="skeleton--short" /></span></div></div>
        ) : column.state === "unavailable" ? (
          <Notice tone="error">Who is waiting for access could not be worked out right now. Try Refresh.</Notice>
        ) : (
          <PeopleTable people={waiting} roles={roles} selfId={user.workos_id} busyId={access.busy} workspaces={column} hint={WAITING_HINT} emptyText="No one is waiting. Everyone who can sign in is in a workspace." onChangeRole={(person, role) => then(access.changeRole(person, role))} onRemove={(person) => then(access.remove(person))} />
        )
      ) : (
        <PeopleTable people={access.people} roles={roles} selfId={user.workos_id} busyId={access.busy} workspaces={column} onChangeRole={(person, role) => then(access.changeRole(person, role))} onRemove={(person) => then(access.remove(person))} />
      )}
    </div>
  );
}
