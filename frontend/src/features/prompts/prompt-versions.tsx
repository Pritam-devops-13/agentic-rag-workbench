"use client";

import { Eye, Rocket, Undo2 } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import type { PromptVersion } from "@/lib/types";

type Props = {
  name: string;
  versions: PromptVersion[];
  /** The version whose text is on show. */
  shown: number;
  /** False for someone who may only read: they can look at every version, and change none. */
  canManage: boolean;
  busy: boolean;
  onShow: (version: number) => void;
  onPromote: (version: number) => void;
};

/** A template, version by version: which is live, which is waiting on staging, and the ways to read one or make it live.
 *  Making a version live is one step the person has to confirm. */
export function PromptVersions({ name, versions, shown, canManage, busy, onShow, onPromote }: Props) {
  const [confirming, setConfirming] = useState<number | null>(null);
  const live = versions.find((item) => item.production)?.version ?? 0;
  const ordered = [...versions].sort((a, b) => b.version - a.version);

  return (
    <section className="versions" aria-label={`Versions of ${name}`}>
      <h3>Versions</h3>
      <table className="people-table versions__table">
        <thead>
          <tr><th scope="col">Version</th><th scope="col">State</th><th scope="col">Description</th><th scope="col"><span className="sr-only">Actions</span></th></tr>
        </thead>
        <tbody>
          {ordered.map((item) => {
            const rollback = !item.production && item.version < live;
            return (
              <tr key={item.version} aria-current={shown === item.version ? "true" : undefined}>
                <td><strong>{item.label}</strong></td>
                <td>
                  {item.production && <span className="document-state">Live</span>}
                  {item.staging && <span className="document-state document-state--draft">Staging</span>}
                  {!item.production && !item.staging && <span className="muted">Earlier version</span>}
                </td>
                <td className="muted">{item.description || "No description"}</td>
                <td className="people-table__actions">
                  <Button variant="ghost" onClick={() => onShow(item.version)} disabled={shown === item.version} icon={<Eye size={15} />} aria-label={`View version ${item.version}`}>{shown === item.version ? "Showing" : "View"}</Button>
                  {canManage && !item.production && (confirming === item.version ? (
                    <span role="group" aria-label={`Confirm making version ${item.version} live`}>
                      <Button onClick={() => { setConfirming(null); onPromote(item.version); }} disabled={busy}>Make {item.label} live</Button>
                      <Button variant="ghost" onClick={() => setConfirming(null)}>Cancel</Button>
                    </span>
                  ) : (
                    <Button variant="secondary" onClick={() => setConfirming(item.version)} disabled={busy} icon={rollback ? <Undo2 size={15} /> : <Rocket size={15} />} aria-label={`${rollback ? "Roll back to" : "Promote"} version ${item.version}`}>{rollback ? "Roll back" : "Promote"}</Button>
                  ))}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {canManage && <p className="muted">A new version waits on staging and nothing uses it until it is made live. Look at what it changes, preview it with some values, then promote it, or roll back to an earlier version at any time.</p>}
    </section>
  );
}
