export function formatBytes(bytes: number): string {
  return bytes < 1_048_576 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${(bytes / 1_048_576).toFixed(1)} MB`;
}

/** "28 Oct 2026, 14:05" in the viewer's time zone; empty for a missing value. */
export function formatDateTime(value: string | null | undefined): string {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleString(undefined, { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
}

/** "28 Oct 2026" in the viewer's time zone; empty for a missing value. */
export function formatDate(value: string | null | undefined): string {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

const EVENT_LABELS: Record<string, string> = {
  uploaded: "Uploaded",
  published: "Published",
  rolled_back: "Rolled back",
  discarded: "Draft discarded",
  deleted: "Deleted",
  superseded: "Replaced by a newer version"
};

/** Plain words for a change-ledger event; an unknown one is shown as written, never hidden. */
export function eventLabel(event: string): string {
  return EVENT_LABELS[event] ?? event.replace(/_/g, " ");
}

/** "12 minutes ago", "Yesterday", "3 days ago"; older than a week falls back to the date. Empty for a missing value. */
export function formatRelative(value: string | null | undefined, now: Date = new Date()): string {
  if (!value) return "";
  const then = new Date(value);
  if (Number.isNaN(then.getTime())) return "";
  const minutes = Math.floor((now.getTime() - then.getTime()) / 60_000);
  if (minutes < 1) return "Just now";
  if (minutes < 60) return `${minutes} ${minutes === 1 ? "minute" : "minutes"} ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} ${hours === 1 ? "hour" : "hours"} ago`;
  const days = Math.floor(hours / 24);
  if (days === 1) return "Yesterday";
  if (days < 7) return `${days} days ago`;
  return then.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

export type DayGroup<T> = { label: string; items: T[] };

/**
 * Newest-first rows under "Today", "Yesterday", "Previous 7 days" and "Earlier", by the viewer's calendar days. Order is
 * kept, so a page appended later simply extends the last group or starts the next.
 */
export function groupByDay<T extends { updated_at: string }>(items: T[], now: Date = new Date()): DayGroup<T>[] {
  const DAY = 86_400_000;
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const labelOf = (value: string) => {
    const time = new Date(value).getTime();
    if (Number.isNaN(time) || time < today - 6 * DAY) return "Earlier";
    if (time >= today) return "Today";
    return time >= today - DAY ? "Yesterday" : "Previous 7 days";
  };
  const groups: DayGroup<T>[] = [];
  for (const item of items) {
    const label = labelOf(item.updated_at);
    const last = groups[groups.length - 1];
    if (last?.label === label) last.items.push(item);
    else groups.push({ label, items: [item] });
  }
  return groups;
}
