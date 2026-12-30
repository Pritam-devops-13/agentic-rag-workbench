import { Skeleton } from "@/components/ui/skeleton";

/** Shown while a workspace page is being fetched, so a slow navigation never looks like a blank screen. */
export default function WorkspaceLoading() {
  return (
    <div className="page-stack" role="status" aria-label="Loading">
      <Skeleton className="skeleton--short" />
      <div className="document-skeletons">{[0, 1, 2].map((n) => <div className="document-skeleton" key={n}><Skeleton className="skeleton--square" /><span><Skeleton /><Skeleton className="skeleton--short" /></span></div>)}</div>
    </div>
  );
}
