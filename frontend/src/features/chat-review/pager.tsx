import { ChevronLeft, ChevronRight } from "lucide-react";

import { Button } from "@/components/ui/button";
import { rangeText } from "@/lib/chat-review";

type Props = {
  offset: number;
  limit: number;
  /** How many rows the current page has. A full page may be followed by another. */
  count: number;
  busy?: boolean;
  onOffset: (offset: number) => void;
};

/** Previous and next for a list the server pages by offset. */
export function Pager({ offset, limit, count, busy = false, onOffset }: Props) {
  const hasPrevious = offset > 0;
  const hasNext = count >= limit;
  if (!hasPrevious && !hasNext) return null;
  const range = rangeText(offset, count);
  return (
    <nav className="review-pager" aria-label="Pages">
      <Button variant="secondary" disabled={!hasPrevious || busy} onClick={() => onOffset(Math.max(0, offset - limit))} icon={<ChevronLeft size={15} />}>Previous</Button>
      {range && <span className="muted" aria-live="polite">Showing {range}</span>}
      <Button variant="secondary" disabled={!hasNext || busy} onClick={() => onOffset(offset + limit)} icon={<ChevronRight size={15} />}>Next</Button>
    </nav>
  );
}
