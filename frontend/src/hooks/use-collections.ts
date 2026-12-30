"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { apiRequest } from "@/lib/api";
import type { Workspace } from "@/lib/channels";
import { createBody, moveBody, moveDocumentBody, type Collection } from "@/lib/collections";

const messageOf = (caught: unknown, fallback: string) => (caught instanceof Error && caught.message ? caught.message : fallback);

export type Outcome<T> = { ok: true; value: T } | { ok: false; message: string };

/** The collections the caller may read and the workspaces they are in, and the two things done to a collection here: create
 *  one in a workspace and move one to another workspace. The server's own message is passed on when it refuses (403 and
 *  404 included). The workspaces are read quietly: a deployment without them just has none to offer. */
export function useCollections() {
  const [collections, setCollections] = useState<Collection[]>([]);
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const newest = useRef(0);

  const load = useCallback(async () => {
    const ticket = ++newest.current;
    setLoading(true);
    const [listed, spaces] = await Promise.allSettled([apiRequest<Collection[]>("/rag/collections"), apiRequest<Workspace[]>("/projects")]);
    if (ticket !== newest.current) return;
    if (listed.status === "fulfilled") { setCollections(Array.isArray(listed.value) ? listed.value : []); setError(null); }
    else setError(messageOf(listed.reason, "Folders could not be loaded."));
    setWorkspaces(spaces.status === "fulfilled" && Array.isArray(spaces.value) ? spaces.value : []);
    setLoading(false);
  }, []);

  useEffect(() => { queueMicrotask(() => void load()); }, [load]);

  /** Create a collection in a workspace (POST /rag/collections with the name and the workspace, nothing else). */
  const create = useCallback(async (projectId: string, name: string): Promise<Outcome<Collection>> => {
    setBusy("new");
    try {
      const made = await apiRequest<Collection>("/rag/collections", { method: "POST", body: JSON.stringify(createBody(projectId, name)) });
      setCollections((current) => [...current.filter((item) => item.id !== made.id), made]);
      return { ok: true, value: made };
    } catch (caught) {
      return { ok: false, message: messageOf(caught, "The folder could not be created.") };
    } finally { setBusy(null); }
  }, []);

  /** Move a collection to another workspace (POST /rag/collections/{id}/move with the workspace). The list is read again after. */
  const move = useCallback(async (collection: Collection, projectId: string): Promise<Outcome<Collection>> => {
    setBusy(collection.id);
    try {
      const moved = await apiRequest<Collection>(`/rag/collections/${encodeURIComponent(collection.id)}/move`, { method: "POST", body: JSON.stringify(moveBody(projectId)) });
      await load();
      return { ok: true, value: moved };
    } catch (caught) {
      return { ok: false, message: messageOf(caught, "The folder could not be moved.") };
    } finally { setBusy(null); }
  }, [load]);

  /** Move one document into a collection (POST /rag/collections/{target}/documents). The caller reads the lists again when done. */
  const moveDocument = useCallback(async (targetId: string, documentId: string): Promise<Outcome<null>> => {
    try {
      await apiRequest<unknown>(`/rag/collections/${encodeURIComponent(targetId)}/documents`, { method: "POST", body: JSON.stringify(moveDocumentBody(documentId)) });
      return { ok: true, value: null };
    } catch (caught) {
      return { ok: false, message: messageOf(caught, "The document could not be moved.") };
    }
  }, []);

  return { collections, workspaces, loading, error, busy, reload: load, create, move, moveDocument };
}
