"use client";

import { ArrowLeft, FolderOpen, Layers } from "lucide-react";
import { useEffect, useId, useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import type { Workspace } from "@/lib/channels";
import type { Collection } from "@/lib/collections";
import { canDeleteCollection, canRenameCollection, collectionsOf, descriptionProblem, DESCRIPTION_MAX, documentsLine, isWatched, NAME_MAX, nameProblem, plural } from "@/lib/workspaces-admin";

import type { useWorkspacesAdmin } from "@/hooks/use-workspaces-admin";

import type { WorkspaceSection } from "./workspace-card";
import { MembersSection } from "./workspace-members";

type Admin = ReturnType<typeof useWorkspacesAdmin>;

export const SECTION_IDS: Record<WorkspaceSection, string> = { folders: "wsa-section-folders", members: "wsa-section-members" };

/** One workspace: its name and description, who holds a role in it, its collections, and the one way to delete it. */
export function WorkspaceDetail({ workspace, agents, admin, initialSection, onBack, onDeleted }: { workspace: Workspace; agents: number; admin: Admin; initialSection?: WorkspaceSection; onBack: () => void; onDeleted: (name: string) => void }) {
  const collections = collectionsOf(admin.collections, workspace.id);
  const [memberCount, setMemberCount] = useState<number | null>(null);

  // A shortcut on the card asks for one section: bring it into view once, when the workspace opens.
  useEffect(() => {
    if (!initialSection) return;
    const reduced = Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)").matches);
    document.getElementById(SECTION_IDS[initialSection])?.scrollIntoView?.({ block: "start", behavior: reduced ? "auto" : "smooth" });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return (
    <div className="wsa-detail">
      <button type="button" className="back-link" onClick={onBack}><ArrowLeft size={15} aria-hidden="true" /> Back to workspaces</button>
      <header className="wsa-detail__head">
        <span className="wsa-detail__tile" aria-hidden="true"><Layers size={24} /></span>
        <div className="wsa-detail__title">
          <h1>{workspace.name}</h1>
          <p className="wsa-chips" aria-label="Contents">
            <span className="wsa-chip">{plural(collections.length, "folder")}</span>
            <span className="wsa-chip">{plural(agents, "agent")}</span>
            {memberCount !== null && <span className="wsa-chip">{plural(memberCount, "member")}</span>}
          </p>
          {workspace.description && <p className="wsa-detail__about">{workspace.description}</p>}
        </div>
      </header>
      <div className="wsa-grid">
        <div className="wsa-col">
          <DetailsForm key={workspace.id} workspace={workspace} admin={admin} />
          <CollectionsSection workspace={workspace} collections={collections} admin={admin} />
        </div>
        <div className="wsa-col">
          <MembersSection workspace={workspace} admin={admin} onCount={(count) => { setMemberCount(count); admin.setMemberCount(workspace.id, count); }} />
          <DangerZone workspace={workspace} admin={admin} onDeleted={onDeleted} />
        </div>
      </div>
    </div>
  );
}

function DetailsForm({ workspace, admin }: { workspace: Workspace; admin: Admin }) {
  const id = useId();
  const [name, setName] = useState(workspace.name);
  const [description, setDescription] = useState(workspace.description ?? "");
  const [problem, setProblem] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const dirty = name !== workspace.name || description !== (workspace.description ?? "");

  async function save(event: FormEvent) {
    event.preventDefault();
    const found = nameProblem(name) ?? descriptionProblem(description);
    setProblem(found);
    setSaved(false);
    if (found) return;
    const result = await admin.update(workspace.id, { name: name.trim(), description: description.trim() });
    if (result.ok) setSaved(true);
    else setProblem(result.message);
  }

  return (
    <section className="wsa-section" aria-label="Details">
      <h2>Details</h2>
      <form className="wsa-form" onSubmit={(event) => void save(event)} noValidate>
        <label className="field" htmlFor={`${id}-name`}>
          <span>Name</span>
          <input id={`${id}-name`} value={name} maxLength={NAME_MAX + 20} onChange={(event) => { setName(event.target.value); setSaved(false); }} aria-invalid={problem !== null && nameProblem(name) !== null} />
        </label>
        <label className="field" htmlFor={`${id}-description`}>
          <span>Description</span>
          <textarea id={`${id}-description`} rows={3} value={description} maxLength={DESCRIPTION_MAX + 50} onChange={(event) => { setDescription(event.target.value); setSaved(false); }} />
          <small className="wsa-hint"><span>What the team uses it for. At most {DESCRIPTION_MAX} characters.</span><span className="wsa-counter">{description.length} / {DESCRIPTION_MAX}</span></small>
        </label>
        {problem && <p className="wsa-error" role="alert">{problem}</p>}
        {saved && !dirty && <p className="wsa-saved" role="status">Saved.</p>}
        <div className="wsa-actions">
          <Button type="submit" disabled={!dirty || admin.busy === workspace.id}>Save</Button>
          <Button type="button" variant="ghost" disabled={!dirty || admin.busy === workspace.id} onClick={() => { setName(workspace.name); setDescription(workspace.description ?? ""); setProblem(null); setSaved(false); }}>Discard</Button>
          {dirty && <span className="wsa-status">Unsaved changes</span>}
        </div>
      </form>
    </section>
  );
}

function CollectionsSection({ workspace, collections, admin }: { workspace: Workspace; collections: Collection[]; admin: Admin }) {
  const [renaming, setRenaming] = useState<string | null>(null);
  const [value, setValue] = useState("");
  const [deleting, setDeleting] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  async function rename(collection: Collection, event: FormEvent) {
    event.preventDefault();
    const found = nameProblem(value);
    if (found) { setProblem(found.replace("workspace", "folder")); return; }
    const result = await admin.renameCollection(collection, value);
    if (result.ok) { setRenaming(null); setProblem(null); } else setProblem(result.message);
  }

  async function remove(collection: Collection) {
    const result = await admin.deleteCollection(collection);
    if (result.ok) { setDeleting(null); setProblem(null); } else setProblem(result.message);
  }

  return (
    <section className="wsa-section" id={SECTION_IDS.folders} aria-label="Folders">
      <h2>Folders</h2>
      <p className="muted">Document folders in this workspace. Everyone with a role here can read and add documents.</p>
      {problem && <p className="wsa-error" role="alert">{problem}</p>}
      {collections.length === 0 ? <p className="muted">No folders yet.</p> : (
        <ul className="wsa-collections">
          {collections.map((collection) => {
            const watched = isWatched(workspace, collection);
            const busy = admin.busy === collection.id;
            return (
              <li key={collection.id}>
                {renaming === collection.id ? (
                  <form className="wsa-inline" onSubmit={(event) => void rename(collection, event)} noValidate>
                    <label className="sr-only" htmlFor={`rename-${collection.id}`}>New name for {collection.name}</label>
                    <input id={`rename-${collection.id}`} value={value} autoFocus onChange={(event) => setValue(event.target.value)} />
                    <Button type="submit" disabled={busy} aria-label={`Save the name of ${collection.name}`}>Save</Button>
                    <Button type="button" variant="ghost" onClick={() => { setRenaming(null); setProblem(null); }}>Cancel</Button>
                  </form>
                ) : deleting === collection.id ? (
                  <div className="wsa-inline" role="group" aria-label={`Delete ${collection.name}`}>
                    <span>Delete <strong>{collection.name}</strong>? It is empty. This cannot be undone.</span>
                    <Button variant="danger" disabled={busy} onClick={() => void remove(collection)}>Delete folder</Button>
                    <Button variant="ghost" onClick={() => { setDeleting(null); setProblem(null); }}>Cancel</Button>
                  </div>
                ) : (
                  <>
                    <span className="wsa-collection__name">
                      <span className="wsa-collection__tile" aria-hidden="true"><FolderOpen size={18} /></span>
                      <strong>{collection.name}</strong>
                      {watched && <span className="agent-tag agent-tag--muted">Watched folder</span>}
                      <small className="wsa-chip">{documentsLine(collection.document_count)}</small>
                    </span>
                    {watched ? <small className="muted">Managed automatically</small> : (
                      <span className="wsa-collection__actions">
                        {canRenameCollection(workspace, collection) && <Button variant="secondary" aria-label={`Rename ${collection.name}`} onClick={() => { setRenaming(collection.id); setValue(collection.name); setDeleting(null); setProblem(null); }}>Rename</Button>}
                        {canDeleteCollection(workspace, collection)
                          ? <Button variant="ghost" aria-label={`Delete ${collection.name}`} onClick={() => { setDeleting(collection.id); setRenaming(null); setProblem(null); }}>Delete</Button>
                          : <small className="wsa-chip wsa-chip--muted">Not empty</small>}
                      </span>
                    )}
                  </>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

function DangerZone({ workspace, admin, onDeleted }: { workspace: Workspace; admin: Admin; onDeleted: (name: string) => void }) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState("");
  const [problem, setProblem] = useState<string | null>(null);

  async function remove(event: FormEvent) {
    event.preventDefault();
    if (typed !== workspace.name) return;
    const result = await admin.remove(workspace.id);
    if (result.ok) onDeleted(workspace.name);
    else setProblem(result.message);
  }

  return (
    <section className="wsa-section wsa-danger" aria-label="Danger zone">
      <h2>Danger zone</h2>
      <p className="muted">A workspace can only be deleted when it is empty: its folders and channels must be removed first. Roles in it end with it.</p>
      {!open ? (
        <Button variant="danger" onClick={() => setOpen(true)}>Delete workspace</Button>
      ) : (
        <form className="wsa-form" onSubmit={(event) => void remove(event)}>
          <label className="field" htmlFor={`${id}-confirm`}>
            <span>Type <strong>{workspace.name}</strong> to delete it for good.</span>
            <input id={`${id}-confirm`} value={typed} autoComplete="off" onChange={(event) => { setTyped(event.target.value); setProblem(null); }} />
          </label>
          {problem && <p className="wsa-error" role="alert">{problem}</p>}
          <div className="wsa-actions">
            <Button type="submit" variant="danger" disabled={typed !== workspace.name || admin.busy === workspace.id}>Delete workspace for good</Button>
            <Button type="button" variant="ghost" onClick={() => { setOpen(false); setTyped(""); setProblem(null); }}>Cancel</Button>
          </div>
        </form>
      )}
    </section>
  );
}
