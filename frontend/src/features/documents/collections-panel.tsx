"use client";

import { FolderOpen } from "lucide-react";
import { useId, useMemo, useState } from "react";

import { Button } from "@/components/ui/button";
import type { Outcome } from "@/hooks/use-collections";
import type { Workspace } from "@/lib/channels";
import {
  LEGACY_NOTE, NOTHING_TO_MOVE, NO_WORKSPACE_HINT, collectionMoveSummary, defaultCollection, documentCountOf, documentsInGeneral, documentsMoveSummary,
  canMove, editableWorkspaces, isLegacy, isWatchCollection, moveKind, moveTargets, placeText, uploadChoices, type Collection
} from "@/lib/collections";
import type { DocumentRecord } from "@/lib/types";

type Props = {
  collections: Collection[];
  workspaces: Workspace[];
  /** Whether the caller is an administrator (features.access_admin): only they move a legacy collection into a workspace. */
  isAdmin: boolean;
  busyId: string | null;
  /** The documents on the page (null until they are loaded): General is emptied document by document. */
  documents: DocumentRecord[] | null;
  onMove: (collection: Collection, projectId: string) => Promise<Outcome<Collection>>;
  onMoveDocument: (targetId: string, documentId: string) => Promise<Outcome<null>>;
  onMoved: (collection: Collection, workspaceName: string) => void;
  onDocumentsMoved: (moved: number, targetName: string, workspaceName: string) => void;
  onFailed: (message: string) => void;
};

/** The collections the caller can read and the workspace each sits in. One that is not in a workspace (made before
 *  collections had to be) says so, and an administrator can move it into one: General by moving its documents into a
 *  workspace's collection (the server never moves General itself), another by moving the whole collection. Both say what
 *  will happen, with the real numbers, before anything is changed, and an empty one has nothing to move. */
export function CollectionsPanel(props: Props) {
  if (!props.collections.length) return null;
  return (
    <section className="document-list-card collections-card" aria-label="Folders">
      <div className="section-heading"><div><h2>Folders</h2><p>Each folder belongs to one workspace; the people in it can read and add documents.</p></div></div>
      <ul className="collection-list">
        {props.collections.map((collection) => <CollectionRow key={collection.id} collection={collection} {...props} busy={props.busyId === collection.id} />)}
      </ul>
    </section>
  );
}

type RowProps = Props & { collection: Collection; busy: boolean };

function CollectionRow(props: RowProps) {
  const { collection, workspaces, isAdmin, documents } = props;
  const legacy = isLegacy(collection);
  // The workspace's watched-folder collection stays where it is, and cannot be renamed or deleted: the server refuses each.
  const watched = isWatchCollection(collection, workspaces);
  const count = documentCountOf(collection, documents);
  const offered = legacy && isAdmin && !watched;
  const kind = moveKind(collection, documents);
  // One already in a workspace: whoever manages it may move it to another workspace (nothing changes here).
  const wholeMove = !legacy && !watched && canMove(collection, isAdmin) && moveTargets(collection, workspaces).length > 0;
  return (
    <li className="collection-row">
      <span className="file-icon"><FolderOpen size={18} aria-hidden="true" /></span>
      <div>
        <strong>{collection.name}</strong>{watched && <span className="document-state">Watched folder</span>}
        <span>{placeText(collection, workspaces)} · {count} {count === 1 ? "document" : "documents"}</span>
        {legacy && <small className="collection-legacy">{LEGACY_NOTE}</small>}
        {offered && kind === "none" && <small className="collection-nothing">{NOTHING_TO_MOVE}</small>}
      </div>
      {(wholeMove || (offered && kind === "collection")) && <MoveWhole {...props} count={count} />}
      {offered && kind === "documents" && <MoveDocuments {...props} />}
    </li>
  );
}

/** A named legacy collection with documents: choose a workspace, read what will happen, confirm. */
function MoveWhole({ collection, workspaces, busy, count, onMove, onMoved, onFailed }: RowProps & { count: number }) {
  const id = useId();
  const [moving, setMoving] = useState(false);
  const [target, setTarget] = useState("");
  const targets = moveTargets(collection, workspaces);
  const workspace = targets.find((item) => item.id === target);

  async function move(event: React.FormEvent) {
    event.preventDefault();
    if (!workspace || busy) return;
    const moved = await onMove(collection, workspace.id);
    if (!moved.ok) { onFailed(moved.message); return; }
    setMoving(false); setTarget("");
    onMoved(collection, workspace.name);
  }

  if (!targets.length) return <span className="collection-hint"><Button variant="secondary" type="button" disabled aria-describedby={`${id}-hint`}>Move to workspace</Button><small id={`${id}-hint`}>{NO_WORKSPACE_HINT}</small></span>;
  if (!moving) return <Button variant="secondary" type="button" onClick={() => setMoving(true)} aria-label={`Move to workspace: ${collection.name}`}>Move to workspace</Button>;
  return (
    <form className="collection-move" onSubmit={(event) => void move(event)}>
      <label className="sr-only" htmlFor={`${id}-to`}>Workspace to move {collection.name} to</label>
      <select id={`${id}-to`} value={target} onChange={(event) => setTarget(event.target.value)} disabled={busy}>
        <option value="">Choose a workspace</option>
        {targets.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select>
      {workspace && <p className="collection-move__summary" role="status">{collectionMoveSummary(collection.name, count, workspace.name)}</p>}
      <Button type="submit" disabled={!workspace || busy}>{workspace ? "Confirm move" : "Move"}</Button>
      <Button type="button" variant="ghost" onClick={() => { setMoving(false); setTarget(""); }} disabled={busy}>Cancel</Button>
    </form>
  );
}

/** General, which the server never moves as a whole: move its documents, one after another, into a workspace's collection. */
function MoveDocuments({ collection, collections, workspaces, documents, onMoveDocument, onDocumentsMoved, onFailed }: RowProps) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const [workspaceId, setWorkspaceId] = useState("");
  const [targetId, setTargetId] = useState("");
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null);
  const items = useMemo(() => documentsInGeneral(documents ?? []), [documents]);
  const spaces = editableWorkspaces(workspaces);
  const choices = uploadChoices(collections);
  const workspace = spaces.find((item) => item.id === workspaceId);
  const inside = choices.filter((item) => item.project_id === workspace?.id);
  const target = inside.find((item) => item.id === targetId);
  const running = progress !== null;

  function pickWorkspace(next: string) {
    setWorkspaceId(next);
    setTargetId(defaultCollection(choices, spaces.find((item) => item.id === next))?.id ?? "");
  }

  async function run(event: React.FormEvent) {
    event.preventDefault();
    if (!workspace || !target || running || !items.length) return;
    let done = 0;
    setProgress({ done, total: items.length });
    for (const item of items) {
      const moved = await onMoveDocument(target.id, item.document_id);
      if (!moved.ok) {
        setProgress(null);
        onDocumentsMoved(done, target.name, workspace.name);
        onFailed(`Moved ${done} of ${items.length}. Stopped at ${item.filename}: ${moved.message}`);
        return;
      }
      done += 1;
      setProgress({ done, total: items.length });
    }
    setProgress(null); setOpen(false); setWorkspaceId(""); setTargetId("");
    onDocumentsMoved(done, target.name, workspace.name);
  }

  if (!spaces.length) return <span className="collection-hint"><Button variant="secondary" type="button" disabled aria-describedby={`${id}-hint`}>Move {items.length} {items.length === 1 ? "document" : "documents"}</Button><small id={`${id}-hint`}>{NO_WORKSPACE_HINT}</small></span>;
  if (!open) return <Button variant="secondary" type="button" onClick={() => setOpen(true)} aria-label={`Move the documents of ${collection.name} to a workspace`}>Move {items.length} {items.length === 1 ? "document" : "documents"}</Button>;
  return (
    <form className="collection-move" onSubmit={(event) => void run(event)}>
      <label className="sr-only" htmlFor={`${id}-ws`}>Workspace to move the documents to</label>
      <select id={`${id}-ws`} value={workspaceId} onChange={(event) => pickWorkspace(event.target.value)} disabled={running}>
        <option value="">Choose a workspace</option>
        {spaces.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select>
      {workspace && (
        <>
          <label className="sr-only" htmlFor={`${id}-col`}>Folder to move the documents into</label>
          <select id={`${id}-col`} value={targetId} onChange={(event) => setTargetId(event.target.value)} disabled={running}>
            <option value="">Choose a folder</option>
            {inside.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
        </>
      )}
      {workspace && target && <p className="collection-move__summary" role="status">{documentsMoveSummary(items.length, target.name, workspace.name)}</p>}
      {running && <p className="collection-move__progress" role="status" aria-live="polite">Moved {progress.done} of {progress.total}</p>}
      <Button type="submit" disabled={!workspace || !target || running}>{running ? "Moving…" : `Move ${items.length} ${items.length === 1 ? "document" : "documents"}`}</Button>
      <Button type="button" variant="ghost" onClick={() => { setOpen(false); setWorkspaceId(""); setTargetId(""); }} disabled={running}>Cancel</Button>
    </form>
  );
}
