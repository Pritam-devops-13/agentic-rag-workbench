"use client";

import { Skeleton } from "@/components/ui/skeleton";
import { InspectorControls } from "@/features/access/inspector-controls";
import { InspectorSection } from "@/features/access/inspector-section";
import type { AccessDirectory } from "@/hooks/use-access-directory";
import { addWho, whoKey, type ScreenState, type Who } from "@/lib/access-inspector";
import { EMPTY_SNAPSHOT, snapshotLoaded, type AccessMatrixSnapshot } from "@/lib/access-matrix";

/** `snapshot` is null until the slow access snapshot has arrived: the person and group lists (`directory`) do not wait for it. */
type Props = { snapshot: AccessMatrixSnapshot | null; directory: AccessDirectory; state: ScreenState; onState: (change: Partial<ScreenState>) => void; onSaved: () => void };

/** Check access: pick people or groups and see, for each, workspace by workspace, what they can do and why. One card each, in the order picked. */
export function AccessInspector({ snapshot: loadedSnapshot, directory, state, onState, onSaved }: Props) {
  const snapshot = loadedSnapshot ?? EMPTY_SNAPSHOT;
  // "Show everything" with no workspace chosen names every workspace in the request, so only that case has to wait for the snapshot.
  const waitingForWorkspaces = !snapshotLoaded(snapshot) && state.scope === "selected" && state.projects.length === 0;
  const projectIds = snapshot.projects.map((project) => project.id);
  /** A group or member named on a card is added below (when there is room). */
  const open = (who: Who) => onState({ who: addWho(state.who, who) });

  return (
    <div className="page-stack">
      <InspectorControls snapshot={snapshot} directory={directory} state={state} onChange={onState} />
      {state.who.length === 0 ? (
        <p className="muted">Choose people or groups to see what they can do.</p>
      ) : waitingForWorkspaces ? (
        <div className="document-skeletons">{[0, 1, 2].map((n) => <div className="document-skeleton" key={n}><Skeleton className="skeleton--square" /><span><Skeleton /><Skeleton className="skeleton--short" /></span></div>)}</div>
      ) : (
        state.who.map((who) => (
          <InspectorSection key={whoKey(who)} who={who} snapshot={snapshot} state={state} projectIds={projectIds} onState={onState} onOpen={open} onSaved={onSaved}
            onRemove={state.who.length > 1 ? () => onState({ who: state.who.filter((item) => whoKey(item) !== whoKey(who)) }) : undefined} />
        ))
      )}
    </div>
  );
}
