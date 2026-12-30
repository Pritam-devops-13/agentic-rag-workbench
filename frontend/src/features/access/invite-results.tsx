"use client";

import { Button } from "@/components/ui/button";
import { STATUS_LABELS, summaryText, type InviteResponse } from "@/lib/invitations";

/** What happened to each address, in the order they were sent. Never a link: the server does not return one. */
export function InviteResults({ response, onDismiss, title }: { response: InviteResponse; onDismiss: () => void; title?: string }) {
  return (
    <div className="inv-results" role="status" aria-label="Invitation results">
      <div className="inv-results__head">
        <strong>{title ?? summaryText(response)}</strong>
        <Button variant="ghost" onClick={onDismiss}>Dismiss</Button>
      </div>
      <ol>
        {response.results.map((result, n) => (
          <li key={`${n}-${result.email}`} data-status={result.status}>
            <span className="inv-results__email">{result.email}</span>
            <span className="inv-status" data-status={result.status}>{STATUS_LABELS[result.status] ?? result.status}</span>
            <span className="muted">{result.detail || (result.status === "sent" ? "Invitation sent." : result.status === "added" ? "Added." : "")}</span>
          </li>
        ))}
      </ol>
    </div>
  );
}
