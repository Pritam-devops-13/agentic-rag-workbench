import { MessagesSquare, RefreshCw } from "lucide-react";
import type { ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import type { PersonChoice, ReviewFailure } from "@/lib/chat-review";

type Props = {
  loading: boolean;
  failure: ReviewFailure | null;
  empty: boolean;
  /** What to say when the list is empty. */
  emptyTitle: string;
  emptyText: string;
  /** What the list is, for the failure's title and the loading status. */
  what: string;
  onRetry: () => void;
  children: ReactNode;
};

/** The three states every list on these screens shares: still loading, could not be loaded, nothing to show. */
export function ListFrame({ loading, failure, empty, emptyTitle, emptyText, what, onRetry, children }: Props) {
  if (failure) {
    return <div className="empty-state empty-state--small" role="alert"><h3>The {what} could not be loaded</h3><p>{failure.message}</p><Button variant="secondary" onClick={onRetry}>Try again</Button></div>;
  }
  if (loading) {
    return <div className="document-skeletons" role="status" aria-label={`Loading ${what}`}>{[0, 1].map((n) => <div className="document-skeleton" key={n}><Skeleton className="skeleton--square" /><span><Skeleton /><Skeleton className="skeleton--short" /></span></div>)}</div>;
  }
  if (empty) return <div className="empty-state empty-state--small review-empty" role="status"><span aria-hidden="true"><MessagesSquare size={26} /></span><h3>{emptyTitle}</h3><p>{emptyText}</p></div>;
  return <>{children}</>;
}

/** The filter bar of a list: one card with labelled fields and, aligned with their bottom edge, Refresh. */
export function ReviewControls({ loading, onRefresh, children }: { loading: boolean; onRefresh: () => void; children: ReactNode }) {
  return (
    <div className="review-controls">
      {children}
      <Button variant="secondary" onClick={onRefresh} disabled={loading} icon={<RefreshCw className={loading ? "spin" : ""} size={15} />}>Refresh</Button>
    </div>
  );
}

type MemberFieldProps = { id: string; value: string; people: PersonChoice[]; onChange: (member: string) => void };

/** The Member filter: everyone, or one of the people the list has shown. */
export function MemberField({ id, value, people, onChange }: MemberFieldProps) {
  return (
    <label className="field review-field review-field--member" htmlFor={id}>
      <span>Member</span>
      <select id={id} value={value} onChange={(event) => onChange(event.target.value)}>
        <option value="">Everyone</option>
        {people.map((person) => <option key={person.id} value={person.id}>{person.label}</option>)}
      </select>
    </label>
  );
}
