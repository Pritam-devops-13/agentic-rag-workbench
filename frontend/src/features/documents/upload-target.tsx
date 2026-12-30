"use client";

import { FolderPlus, LoaderCircle } from "lucide-react";
import { useId, useState, type Ref } from "react";

import { Button } from "@/components/ui/button";
import type { Outcome } from "@/hooks/use-collections";
import type { Workspace } from "@/lib/channels";
import { NAME_MAX, defaultCollection, editableWorkspaces, validName, type Collection } from "@/lib/collections";

type Props = {
  /** The collections a document may go into (already narrowed to what this person may upload to). */
  choices: Collection[];
  workspaces: Workspace[];
  /** An administrator chooses a workspace first and then a collection in it; nobody has a "no collection" or legacy choice. */
  isAdmin?: boolean;
  loading: boolean;
  value: string;
  onChange: (id: string) => void;
  selectRef: Ref<HTMLSelectElement>;
  busy: boolean;
  onCreate: (projectId: string, name: string) => Promise<Outcome<Collection>>;
  /** A collection was made: the page chooses it and says so. */
  onCreated: (collection: Collection, workspaceName: string) => void;
  onFailed: (message: string) => void;
};

/** Where an uploaded document goes: a collection in a workspace, chosen before anything is sent. When the person has a
 *  workspace but no collection to use, a collection can be made here (a workspace and a name). */
export function UploadTarget({ choices, workspaces, isAdmin = false, loading, value, onChange, selectRef, busy, onCreate, onCreated, onFailed }: Props) {
  const id = useId();
  const editable = editableWorkspaces(workspaces);
  const [toggled, setToggled] = useState<boolean | null>(null);
  const [projectId, setProjectId] = useState("");
  const [name, setName] = useState("");
  const open = editable.length > 0 && (toggled ?? (!loading && choices.length === 0));
  // A single workspace to choose from is chosen for the person; with several they pick.
  const workspace = projectId || (editable.length === 1 ? editable[0].id : "");
  const named = validName(name);

  const inWorkspaces = workspaces.map((item) => ({ item, list: choices.filter((choice) => choice.project_id === item.id) })).filter((group) => group.list.length > 0);
  const known = new Set(inWorkspaces.flatMap((group) => group.list.map((choice) => choice.id)));
  // A workspace the person's list does not name still gets its collections shown, under a plain label.
  const other = choices.filter((choice) => !known.has(choice.id));
  // An administrator's first choice: the workspace the chosen collection is in.
  const chosen = choices.find((choice) => choice.id === value);
  const adminWorkspace = chosen?.project_id ?? "";
  const adminChoices = choices.filter((choice) => choice.project_id === adminWorkspace);

  async function create(event: React.FormEvent) {
    event.preventDefault();
    if (!workspace || !named || busy) return;
    const made = await onCreate(workspace, named);
    if (!made.ok) { onFailed(made.message); return; }
    setName(""); setToggled(false);
    onCreated(made.value, workspaces.find((item) => item.id === workspace)?.name ?? "the workspace");
  }

  return (
    <section className="upload-target" aria-label="Where documents go" aria-busy={loading}>
      {isAdmin ? (
        <>
          <div className="field">
            <label htmlFor={`${id}-admin-workspace`}>Upload to workspace</label>
            <select id={`${id}-admin-workspace`} ref={selectRef} value={adminWorkspace} disabled={loading} onChange={(event) => onChange(defaultCollection(choices, workspaces.find((item) => item.id === event.target.value))?.id ?? "")}>
              <option value="">{loading ? "Loading workspaces…" : "Choose a workspace"}</option>
              {workspaces.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
            </select>
          </div>
          <div className="field">
            <label htmlFor={`${id}-collection`}>Upload into</label>
            <select id={`${id}-collection`} value={value} disabled={loading || !adminWorkspace} aria-describedby={`${id}-help`} onChange={(event) => onChange(event.target.value)}>
              <option value="">{adminWorkspace ? "Choose a folder" : "Choose a workspace first"}</option>
              {adminChoices.map((choice) => <option key={choice.id} value={choice.id}>{choice.name}</option>)}
            </select>
            <small id={`${id}-help`} className="muted">Files go into the chosen workspace&apos;s uploads folder and are indexed straight away.</small>
          </div>
        </>
      ) : (
        <div className="field">
          <label htmlFor={`${id}-collection`}>Upload into</label>
          <select id={`${id}-collection`} ref={selectRef} value={value} disabled={loading} aria-describedby={`${id}-help`} onChange={(event) => onChange(event.target.value)}>
            <option value="">{loading ? "Loading folders…" : "Choose a folder"}</option>
            {inWorkspaces.map(({ item, list }) => <optgroup key={item.id} label={`Workspace: ${item.name}`}>{list.map((choice) => <option key={choice.id} value={choice.id}>{choice.name}</option>)}</optgroup>)}
            {other.length > 0 && <optgroup label="Other workspaces">{other.map((choice) => <option key={choice.id} value={choice.id}>{choice.name}</option>)}</optgroup>}
          </select>
          <small id={`${id}-help`} className="muted">
            {!loading && choices.length === 0
              ? editable.length ? "You have no folder to upload into yet. Create one in a workspace below." : "You are not in a workspace with a folder yet. Ask an administrator to add you to one."
              : "Documents go into a workspace's folder, and everyone in the workspace can use them."}
          </small>
        </div>
      )}
      {editable.length > 0 && !open && <Button variant="ghost" type="button" onClick={() => setToggled(true)} icon={<FolderPlus size={16} />}>Create a folder</Button>}
      {open && (
        <form className="upload-target__new" aria-label="Create a folder" onSubmit={(event) => void create(event)}>
          <div className="field">
            <label htmlFor={`${id}-workspace`}>Workspace</label>
            <select id={`${id}-workspace`} value={workspace} onChange={(event) => setProjectId(event.target.value)}>
              <option value="">Choose a workspace</option>
              {editable.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
            </select>
          </div>
          <div className="field">
            <label htmlFor={`${id}-name`}>Folder name</label>
            <input id={`${id}-name`} value={name} maxLength={NAME_MAX} placeholder="For example, Contracts" autoComplete="off" onChange={(event) => setName(event.target.value)} />
          </div>
          <Button type="submit" disabled={busy || !workspace || !named} icon={busy ? <LoaderCircle className="spin" size={16} /> : <FolderPlus size={16} />}>Create folder</Button>
          {choices.length > 0 && <Button type="button" variant="ghost" onClick={() => setToggled(false)}>Cancel</Button>}
        </form>
      )}
    </section>
  );
}
