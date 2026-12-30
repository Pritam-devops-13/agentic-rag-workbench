"use client";

import { RefreshCw } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { RequestForm } from "@/features/requests/request-form";
import { RequestList } from "@/features/requests/request-list";
import { useMyRequests } from "@/hooks/use-access-requests";
import { useWorkspaces } from "@/hooks/use-channels";
import { manageable } from "@/lib/access-requests";

/** My requests: what the caller has asked an administrator for, and how each ended. Whoever owns a workspace can also
 *  make a new request here. */
export default function RequestsPage() {
  const mine = useMyRequests();
  const { workspaces } = useWorkspaces();
  const owned = manageable(workspaces);

  return (
    <div className="page-stack requests-page">
      <header className="page-heading">
        <div>
          <h1>My requests</h1>
          <p>Some changes are an administrator&apos;s to make. A workspace owner can ask for one here, and follow what became of it.</p>
        </div>
        <div className="page-actions">
          <Button variant="secondary" onClick={mine.refresh} disabled={mine.loading} icon={<RefreshCw className={mine.loading ? "spin" : ""} size={15} />}>Refresh</Button>
        </div>
      </header>

      {owned.length > 0 && <RequestForm workspaces={owned} onSubmitted={mine.refresh} />}

      <section aria-labelledby="my-requests-heading" className="request-section">
        <h2 id="my-requests-heading">Your requests</h2>
        {mine.failure ? (
          <div className="empty-state empty-state--small" role="alert"><h3>Your requests could not be loaded</h3><p>{mine.failure.message}</p><Button variant="secondary" onClick={mine.refresh}>Try again</Button></div>
        ) : mine.loading ? (
          <div className="document-skeletons" role="status" aria-label="Loading requests">{[0, 1].map((n) => <div className="document-skeleton" key={n}><Skeleton className="skeleton--square" /><span><Skeleton /><Skeleton className="skeleton--short" /></span></div>)}</div>
        ) : mine.requests.length === 0 ? (
          <div className="empty-state empty-state--small"><h3>You have not made any requests</h3><p>{owned.length > 0 ? "Use the form above to ask an administrator for something." : "Requests are made by the owner of a workspace. When you make or are the subject of one, it is listed here."}</p></div>
        ) : (
          <RequestList requests={mine.requests} label="Your requests" />
        )}
      </section>
    </div>
  );
}
