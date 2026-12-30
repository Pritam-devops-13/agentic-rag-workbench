"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { Skeleton } from "@/components/ui/skeleton";
import { InspectorResultView } from "@/features/access/inspector-result";
import { useAccessInspector } from "@/hooks/use-access-inspector";
import { subjectPath, type ScreenState, type Who } from "@/lib/access-inspector";
import type { AccessMatrixSnapshot } from "@/lib/access-matrix";

type Props = {
  who: Who;
  snapshot: AccessMatrixSnapshot;
  state: ScreenState;
  projectIds: string[];
  onState: (change: Partial<ScreenState>) => void;
  onOpen: (who: Who) => void;
  onSaved: () => void;
  /** Take this card away; only offered while more than one is on show. */
  onRemove?: () => void;
};

/** The person or group on show: its request, its loading and error, its role changes. */
export function InspectorSection({ who, snapshot, state, projectIds, onState, onOpen, onSaved, onRemove }: Props) {
  const inspector = useAccessInspector(subjectPath(who, state, projectIds, { page: state.page }));
  const { result } = inspector;
  // Compact by default; this card (not remembered) can show everything.
  const [detailed, setDetailed] = useState(false);

  async function change(...args: Parameters<typeof inspector.change>) {
    const saved = await inspector.change(...args);
    if (saved) onSaved();
    return saved;
  }

  return (
    <div className="ao-section" data-who={`${who.kind}:${who.id}`}>
      <div className="ao-section__tools">
        <button type="button" className="ao-details-toggle" aria-expanded={detailed} onClick={() => setDetailed((on) => !on)}>{detailed ? "Hide details" : "Show details"}</button>
        {onRemove && <button type="button" className="icon-button ao-section__remove" aria-label={`Remove ${result?.subject.name ?? who.id} from the list`} onClick={onRemove}>✕</button>}
      </div>
      {inspector.failure && <Notice tone="error" onDismiss={inspector.dismissFailure}>{inspector.failure.message}</Notice>}
      {result && inspector.error && <Notice tone="error">{inspector.error}</Notice>}
      {result ? (
        <InspectorResultView result={result} snapshot={snapshot} state={state} pending={inspector.pending} busy={inspector.busy} onState={onState} onChange={change} onOpen={onOpen} detailed={detailed} />
      ) : inspector.error ? (
        <div className="ao-empty" role="alert">
          <p>{inspector.error}</p>
          <Button variant="secondary" onClick={inspector.retry}>Retry</Button>
        </div>
      ) : (
        <div className="document-skeletons" role="status" aria-label="Loading access…">{[0, 1, 2].map((n) => <div className="document-skeleton" key={n}><Skeleton className="skeleton--square" /><span><Skeleton /><Skeleton className="skeleton--short" /></span></div>)}</div>
      )}
    </div>
  );
}
