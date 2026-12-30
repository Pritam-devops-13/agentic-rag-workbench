import type { ReactNode } from "react";

import {
  KIND_LABELS,
  STATUS_LABELS,
  decisionText,
  outcomeText,
  requesterText,
  subjectText,
  workspaceText,
  type AccessRequest
} from "@/lib/access-requests";
import { formatDateTime } from "@/lib/format";

/** The status in words, so it never rests on colour alone; the colour only reinforces it. */
export function StatusBadge({ status }: { status: AccessRequest["status"] }) {
  return <span className="request-status" data-status={status}>{STATUS_LABELS[status]}</span>;
}

type CardProps = {
  request: AccessRequest;
  /** Administrators also see who asked; the requester already knows. */
  showRequester?: boolean;
  children?: ReactNode;
};

/** One request: what was asked, of which workspace, why, and (once decided) who decided it, when, and what they said. */
export function RequestCard({ request, showRequester = false, children }: CardProps) {
  const outcome = outcomeText(request);
  const decided = decisionText(request);
  const isAgent = request.kind === "create_agent" || request.kind === "delete_agent";
  return (
    <li className="request-card">
      <article aria-label={`${KIND_LABELS[request.kind]}: ${subjectText(request)}`}>
        <header className="request-card__head">
          <h3>{KIND_LABELS[request.kind]}</h3>
          <StatusBadge status={request.status} />
        </header>
        <dl className="request-card__facts">
          <div><dt>Workspace</dt><dd>{workspaceText(request)}</dd></div>
          <div><dt>{isAgent ? "Agent" : "Person"}</dt><dd>{subjectText(request)}</dd></div>
          {showRequester && <div><dt>Requested by</dt><dd>{requesterText(request)}</dd></div>}
          {request.kind === "create_agent" && request.agent_purpose && <div><dt>Purpose</dt><dd>{request.agent_purpose}</dd></div>}
          <div><dt>Reason</dt><dd>{request.reason}</dd></div>
          <div><dt>Requested</dt><dd><time dateTime={request.created_at}>{formatDateTime(request.created_at)}</time></dd></div>
        </dl>
        {request.status !== "pending" && (
          <div className="request-card__decision">
            <p><strong>{decided}</strong></p>
            {outcome && <p>{outcome}</p>}
            {request.decision_note && <p className="request-card__note">Note: {request.decision_note}</p>}
          </div>
        )}
        {children}
      </article>
    </li>
  );
}

/** A list of requests, newest first as the server gave them. */
export function RequestList({ requests, showRequester = false, label, renderActions }: { requests: AccessRequest[]; showRequester?: boolean; label: string; renderActions?: (request: AccessRequest) => ReactNode }) {
  return (
    <ul className="request-list" aria-label={label}>
      {requests.map((request) => <RequestCard key={request.id} request={request} showRequester={showRequester}>{renderActions?.(request)}</RequestCard>)}
    </ul>
  );
}
