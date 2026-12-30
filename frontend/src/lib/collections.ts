import type { Workspace } from "@/lib/channels";
import type { DocumentRecord } from "@/lib/types";

/** Collections: the sets of documents that sit inside a workspace (GET /rag/collections). Documents always go into a
 *  workspace's collection; whoever is in the workspace reads and writes it, and there is no narrower audience. A collection
 *  made before that rule may have no workspace (a "legacy" one) until an administrator moves it into one. Pure: the server
 *  decides what anyone may do, and these helpers only shape what the screen offers. */

export const NAME_MAX = 80;

export type Collection = {
  id: string;
  name: string;
  /** The workspace it sits in; null or absent for a legacy collection. */
  project_id?: string | null;
  document_count: number;
  /** What the caller may do with it. */
  can?: { write: boolean; manage: boolean } | null;
};

export const LEGACY_NOTE = "Not in a workspace (legacy). An administrator moves it into one.";

export const isLegacy = (collection: Pick<Collection, "project_id">): boolean => !collection.project_id;

/** A workspace the caller may put a new collection in. The server says so with `can.edit`; without an answer it is offered. */
export const editableWorkspaces = (workspaces: Workspace[]): Workspace[] => workspaces.filter((workspace) => workspace.can?.edit !== false);

/** The collections a document may be uploaded into: the workspace ones the caller may write to, for an administrator too.
 *  A legacy collection (not in a workspace) is no longer an upload target for anyone; an administrator only moves it into one. */
export function uploadChoices(collections: Collection[]): Collection[] {
  return collections.filter((collection) => !isLegacy(collection) && collection.can?.write !== false);
}

/** Whether this is a workspace's auto-created watched-folder collection (the server refuses to rename, delete or move it). */
export const isWatchCollection = (collection: Collection, workspaces: Workspace[]): boolean =>
  workspaces.some((workspace) => workspace.watch_collection_id === collection.id);

/** The collection an administrator starts on once a workspace is chosen: its watched-folder one, else the first. */
export function defaultCollection(choices: Collection[], workspace: Workspace | undefined): Collection | undefined {
  const inside = choices.filter((collection) => collection.project_id === workspace?.id);
  return inside.find((collection) => collection.id === workspace?.watch_collection_id) ?? inside[0];
}

/** Whether to offer "Move to workspace": a legacy collection only to an administrator, any other to whoever manages it. */
export const canMove = (collection: Collection, isAdmin: boolean): boolean => (isLegacy(collection) ? isAdmin : collection.can?.manage === true);

/** The workspaces a collection can move to: every other one the caller may edit. */
export const moveTargets = (collection: Collection, workspaces: Workspace[]): Workspace[] => editableWorkspaces(workspaces).filter((workspace) => workspace.id !== collection.project_id);

/** The trimmed name when it is a valid one (1 to 80 characters); null otherwise. */
export function validName(value: string): string | null {
  const name = value.trim();
  return name.length >= 1 && name.length <= NAME_MAX ? name : null;
}

/** The body of POST /rag/collections: a name and the workspace. There is no visibility to choose. */
export const createBody = (projectId: string, name: string): { name: string; project_id: string } => ({ name, project_id: projectId });

/** The body of POST /rag/collections/{id}/move: always another workspace, never out to the organization. */
export const moveBody = (projectId: string): { project_id: string } => ({ project_id: projectId });

/** Where a collection sits, in words: the workspace's name, or the legacy words. */
export function placeText(collection: Collection, workspaces: Workspace[]): string {
  if (isLegacy(collection)) return "Not in a workspace";
  return workspaces.find((workspace) => workspace.id === collection.project_id)?.name ?? "A workspace";
}

/** The id of the default collection: it is virtual, always exists, and is never moved as a whole. */
export const GENERAL_ID = "general";
export const isGeneral = (collection: Pick<Collection, "id">): boolean => collection.id === GENERAL_ID;

export const NOTHING_TO_MOVE = "No documents to move. Create a new folder in a workspace instead.";
export const NO_WORKSPACE_HINT = "Create a workspace first.";

/** The documents that sit in the default collection (a record with no collection is in it). */
export const documentsInGeneral = (documents: DocumentRecord[]): DocumentRecord[] =>
  documents.filter((item) => !item.collection_id || item.collection_id === GENERAL_ID);

/** How many documents a legacy collection holds, for deciding what to offer: the documents themselves for General when
 *  they are loaded, the collection's own count otherwise. */
export function documentCountOf(collection: Collection, documents: DocumentRecord[] | null): number {
  return isGeneral(collection) && documents ? documentsInGeneral(documents).length : collection.document_count;
}

export type MoveKind = "none" | "documents" | "collection";

/** What an administrator can do with a legacy collection: nothing (it is empty), move its documents one by one into a
 *  workspace's collection (General, which the server never moves as a whole), or move the whole named collection. */
export function moveKind(collection: Collection, documents: DocumentRecord[] | null): MoveKind {
  if (documentCountOf(collection, documents) === 0) return "none";
  return isGeneral(collection) ? "documents" : "collection";
}

/** The body of POST /rag/collections/{target}/documents. */
export const moveDocumentBody = (documentId: string): { document_id: string } => ({ document_id: documentId });

const plural = (count: number, one: string, many: string) => `${count} ${count === 1 ? one : many}`;

/** What moving the documents of General does, in words, before anything is asked of the server. */
export const documentsMoveSummary = (count: number, collectionName: string, workspaceName: string): string =>
  `Moves ${plural(count, "document", "documents")} from General into ${collectionName} in ${workspaceName}. Everyone in that workspace will be able to read them; people outside it will not.`;

/** What moving a whole named collection does, in words. */
export const collectionMoveSummary = (name: string, count: number, workspaceName: string): string =>
  `Moves ${name} and its ${plural(count, "document", "documents")} into ${workspaceName}. Access will follow that workspace's people from now on.`;
