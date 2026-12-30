"use client";

import { RefreshCw } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { Skeleton } from "@/components/ui/skeleton";
import { AgentWork } from "@/features/requests/agent-work";
import { DecisionControls } from "@/features/requests/decision-controls";
import { RequestList } from "@/features/requests/request-list";
import { useAdminRequests, useDecide } from "@/hooks/use-access-requests";
import { useWorkspaceUser } from "@/hooks/use-workspace-user";
import { FILTERS, KIND_LABELS, approvedMessage, rejectedMessage, subjectText, type AccessRequest, type StatusFilter } from "@/lib/access-requests";

/** Pending approvals: every request an owner has made of an administrator, to approve or reject. */
export default function ApprovalsPage() {
  const user = useWorkspaceUser();
  const allowed = user.features?.access_admin === true;
  if (!allowed) {
    return (
      <div className="page-stack">
        <div className="empty-state empty-state--small" role="alert"><h3>Only administrators can see approvals</h3><p>Requests from workspace owners are decided by an administrator. Your own requests are under My requests.</p></div>
      </div>
    );
  }
  return <Approvals />;
}

type Result = { tone: "success" | "error"; text: string };

function Approvals() {
  const [filter, setFilter] = useState<StatusFilter>("pending");
  const list = useAdminRequests(filter);
  const { decide, busyId } = useDecide();
  const [result, setResult] = useState<Result | null>(null);

  async function onDecide(request: AccessRequest, action: "approve" | "reject", note: string) {
    setResult(null);
    const outcome = await decide(request.id, action, note);
    if ("request" in outcome) {
      setResult({ tone: "success", text: `${action === "approve" ? approvedMessage(outcome.request) : rejectedMessage} (${KIND_LABELS[request.kind]}: ${subjectText(request)})` });
    } else {
      setResult({ tone: "error", text: outcome.failure.kind === "conflict" ? "This request has already been decided. The list has been refreshed." : outcome.failure.message });
    }
    list.refresh();
  }

  const busy = busyId !== null;
  return (
    <div className="page-stack approvals-page">
      <header className="page-heading">
        <div>
          <h1>Approvals</h1>
          <p>Requests from workspace owners. Approving one makes the change, or hands you the agent to build or delete.</p>
        </div>
        <div className="page-actions">
          <Button variant="secondary" onClick={list.refresh} disabled={list.loading} icon={<RefreshCw className={list.loading ? "spin" : ""} size={15} />}>Refresh</Button>
        </div>
      </header>

      <div className="segmented" role="group" aria-label="Show requests by status">
        {FILTERS.map((item) => <button key={item.value} type="button" aria-pressed={filter === item.value} onClick={() => { setFilter(item.value); setResult(null); }}>{item.label}</button>)}
      </div>

      {result && <Notice tone={result.tone} onDismiss={() => setResult(null)}>{result.text}</Notice>}

      {list.failure ? (
        <div className="empty-state empty-state--small" role="alert"><h3>The requests could not be loaded</h3><p>{list.failure.message}</p><Button variant="secondary" onClick={list.refresh}>Try again</Button></div>
      ) : list.loading ? (
        <div className="document-skeletons" role="status" aria-label="Loading requests">{[0, 1].map((n) => <div className="document-skeleton" key={n}><Skeleton className="skeleton--square" /><span><Skeleton /><Skeleton className="skeleton--short" /></span></div>)}</div>
      ) : list.requests.length === 0 ? (
        <div className="empty-state empty-state--small"><h3>{filter === "pending" ? "Nothing is waiting for you" : "No requests to show"}</h3><p>{filter === "pending" ? "When a workspace owner makes a request, it appears here." : "No request has this status."}</p></div>
      ) : (
        <RequestList
          requests={list.requests}
          showRequester
          label={`${FILTERS.find((item) => item.value === filter)?.label} requests`}
          renderActions={(request) => request.status === "pending" ? (
            <DecisionControls summary={`${KIND_LABELS[request.kind]}: ${subjectText(request)}`} busy={busy} working={busyId === request.id} onDecide={(action, note) => void onDecide(request, action, note)} />
          ) : <AgentWork request={request} />}
        />
      )}
    </div>
  );
}
