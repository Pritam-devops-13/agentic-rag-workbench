"use client";

import { Plus, RefreshCw } from "lucide-react";
import { useMemo, useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { PageHeading } from "@/components/ui/page-heading";
import { SearchField } from "@/components/ui/search-field";
import { Skeleton } from "@/components/ui/skeleton";
import { useWorkspacesAdmin } from "@/hooks/use-workspaces-admin";
import { useWorkspaceUser } from "@/hooks/use-workspace-user";
import { agentCounts, descriptionProblem, DESCRIPTION_MAX, filterWorkspaces, NAME_MAX, nameProblem } from "@/lib/workspaces-admin";

import { WorkspaceCard, type WorkspaceSection } from "./workspace-card";
import { WorkspaceDetail } from "./workspace-detail";

/** Workspaces (administrators only): create one, rename or delete it, see who is in it and what it holds. Who may do what is the
 *  API's decision; this screen only reflects it. Deleting a workspace is refused by the server until it is empty. */
/** A search box only earns its place once the list is longer than a screenful of cards. */
const SEARCH_FROM = 5;

export default function WorkspacesPage() {
  const user = useWorkspaceUser();
  if (user.features?.access_admin !== true) {
    return <div className="empty-state empty-state--small" role="alert"><h3>Only administrators can manage workspaces</h3><p>Ask an administrator to create a workspace or to add you to one.</p></div>;
  }
  return <Manager />;
}

function Manager() {
  const admin = useWorkspacesAdmin();
  const [selected, setSelected] = useState<string | null>(null);
  const [section, setSection] = useState<WorkspaceSection | undefined>(undefined);
  const [creating, setCreating] = useState(false);
  const [search, setSearch] = useState("");
  const [notice, setNotice] = useState<string | null>(null);

  const counts = useMemo(() => agentCounts(admin.agents), [admin.agents]);
  const collectionCounts = useMemo(() => {
    const found = new Map<string, number>();
    for (const item of admin.collections) if (item.project_id) found.set(item.project_id, (found.get(item.project_id) ?? 0) + 1);
    return found;
  }, [admin.collections]);
  const shown = useMemo(() => filterWorkspaces(admin.workspaces, search), [admin.workspaces, search]);
  const current = selected ? admin.workspaces.find((item) => item.id === selected) ?? null : null;

  if (current) {
    return (
      <WorkspaceDetail
        workspace={current}
        agents={counts.get(current.id) ?? 0}
        admin={admin}
        initialSection={section}
        onBack={() => { setSelected(null); setSection(undefined); }}
        onDeleted={(name) => { setSelected(null); setSection(undefined); setNotice(`Workspace ${name} was deleted.`); }}
      />
    );
  }

  return (
    <div className="page-stack">
      <PageHeading
        title="Workspaces"
        description="A workspace holds a team's agents, document folders and channels. People get access to the whole workspace."
        actions={
          <>
            <Button variant="secondary" onClick={() => void admin.reload()} disabled={admin.loading || admin.busy !== null} icon={<RefreshCw className={admin.loading ? "spin" : ""} size={16} />}>Refresh</Button>
            <Button onClick={() => { setCreating(true); setNotice(null); }} disabled={creating} icon={<Plus size={16} />}>New workspace</Button>
          </>
        }
      />
      {notice && <Notice tone="success" onDismiss={() => setNotice(null)}>{notice}</Notice>}
      {admin.error && <Notice tone="error">{admin.error}</Notice>}
      {creating && (
        <CreatePanel
          busy={admin.busy === "new"}
          onCancel={() => setCreating(false)}
          onCreate={async (name, description) => {
            const result = await admin.create(name, description);
            if (result.ok) { setCreating(false); setNotice(`Workspace ${result.value.name} was created.`); setSection(undefined); setSelected(result.value.id); return null; }
            return result.message;
          }}
        />
      )}
      {admin.workspaces.length > SEARCH_FROM && <SearchField label="Search workspaces" value={search} onChange={setSearch} />}
      {admin.loading && admin.workspaces.length === 0 ? (
        <div className="wsa-skeletons" role="status" aria-label="Loading workspaces">{[0, 1, 2].map((n) => <div className="wsa-skeleton" key={n}><Skeleton className="skeleton--square" /><span><Skeleton /><Skeleton className="skeleton--short" /></span></div>)}</div>
      ) : shown.length > 0 ? (
        <ul className="wsa-cards">
          {shown.map((item) => (
            <WorkspaceCard key={item.id} workspace={item} collections={collectionCounts.get(item.id) ?? item.collection_count} agents={counts.get(item.id) ?? 0} members={admin.memberCounts[item.id]} onOpen={(target) => { setSelected(item.id); setSection(target); setNotice(null); }} />
          ))}
        </ul>
      ) : admin.workspaces.length > 0 ? (
        <div className="empty-state empty-state--small" role="status"><h3>No workspace matches</h3><p>Try another name.</p></div>
      ) : !admin.error ? (
        <div className="empty-state empty-state--small" role="status"><h3>No workspaces yet</h3><p>Create the first one.</p></div>
      ) : null}
    </div>
  );
}

function CreatePanel({ busy, onCreate, onCancel }: { busy: boolean; onCreate: (name: string, description: string) => Promise<string | null>; onCancel: () => void }) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [problem, setProblem] = useState<string | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    const found = nameProblem(name) ?? descriptionProblem(description);
    setProblem(found);
    if (found) return;
    setProblem(await onCreate(name, description));
  }

  return (
    <section className="workflow-panel wsa-create" aria-label="New workspace">
      <h2>New workspace</h2>
      <form className="wsa-form" onSubmit={(event) => void submit(event)} noValidate>
        <label className="field">
          <span>Workspace name</span>
          <input value={name} autoFocus maxLength={NAME_MAX + 20} onChange={(event) => setName(event.target.value)} aria-invalid={problem !== null && nameProblem(name) !== null} />
        </label>
        <label className="field">
          <span>Description (optional)</span>
          <textarea rows={2} value={description} maxLength={DESCRIPTION_MAX + 50} onChange={(event) => setDescription(event.target.value)} />
        </label>
        {problem && <p className="wsa-error" role="alert">{problem}</p>}
        <div className="wsa-actions">
          <Button type="submit" disabled={busy}>Create workspace</Button>
          <Button type="button" variant="ghost" onClick={onCancel}>Cancel</Button>
        </div>
      </form>
    </section>
  );
}
