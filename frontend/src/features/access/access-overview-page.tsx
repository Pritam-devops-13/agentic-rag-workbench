"use client";

import { RefreshCw } from "lucide-react";
import { usePathname, useSearchParams } from "next/navigation";
import { useMemo } from "react";

import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { Skeleton } from "@/components/ui/skeleton";
import { AccessInspector } from "@/features/access/access-inspector";
import { OverviewMap } from "@/features/access/overview-map";
import { useAccessDirectory } from "@/hooks/use-access-directory";
import { useAccessMatrix } from "@/hooks/use-access-matrix";
import { encodeState, parseState, withChange, type ScreenState } from "@/lib/access-inspector";
import { buildOverview } from "@/lib/access-overview";

/** One page for administrators with two views: the Overview (a map of workspaces and who is in them) and Check access
 *  (one person or group in detail). The view and everything chosen in it live in the address, so it can be shared. */
export default function AccessOverviewPage() {
  const matrix = useAccessMatrix();
  const directory = useAccessDirectory();
  const pathname = usePathname();
  const params = useSearchParams();
  const state = useMemo(() => parseState(params), [params]);
  const { snapshot } = matrix;
  const overview = useMemo(() => (snapshot ? buildOverview(snapshot) : null), [snapshot]);

  // The address is only updated (Next.js keeps useSearchParams in step with it). router.replace would ask the server for the
  // page again on every choice, which made the screen unresponsive for a few seconds after picking someone.
  function go(change: Partial<ScreenState>) {
    window.history.replaceState(null, "", `${pathname}${encodeState(withChange(state, change))}`);
  }
  const tab = (name: ScreenState["tab"], label: string) => (
    <button role="tab" aria-selected={state.tab === name} className={state.tab === name ? "is-active" : ""} onClick={() => go({ tab: name, page: state.page })}>{label}</button>
  );

  return (
    <div className="page-stack access-page access-overview">
      <header className="page-heading">
        <div><h1>Access overview</h1><p>See which workspaces people and groups can reach, and check one person or group in detail.</p></div>
        <Button variant="secondary" onClick={() => void matrix.refresh()} disabled={matrix.reloading} icon={<RefreshCw className={matrix.reloading ? "spin" : ""} size={16} />}>Refresh</Button>
      </header>
      <div className="access-tabs" role="tablist" aria-label="Views">{tab("overview", "Overview")}{tab("check", "Check access")}</div>
      {matrix.error && <Notice tone="error">{matrix.error}</Notice>}
      {state.tab === "check" && directory.error && <Notice tone="error">{directory.error}</Notice>}
      {state.tab === "check" ? (
        <AccessInspector snapshot={snapshot} directory={directory} state={state} onState={go} onSaved={() => void matrix.refresh(true)} />
      ) : !snapshot || !overview ? (
        matrix.loading ? <div className="document-skeletons">{[0, 1, 2].map((n) => <div className="document-skeleton" key={n}><Skeleton className="skeleton--square" /><span><Skeleton /><Skeleton className="skeleton--short" /></span></div>)}</div> : null
      ) : (
        <OverviewMap overview={overview} truncated={snapshot.truncated} onInspect={(id) => go({ tab: "check", projects: [id] })} />
      )}
    </div>
  );
}
