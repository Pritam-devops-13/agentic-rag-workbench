import { answersText, deletedByText, isDeletion, memberText, reviewerText, turnsShownText, whenText, type ReviewEntry } from "@/lib/chat-review";

type Props = {
  entries: ReviewEntry[];
  label: string;
  /** "mine": the person whose chats were opened reads who did it. "log": the owner or administrator reads their log, which
   *  also says whose chat it was. */
  kind: "mine" | "log";
  /** What the entry says about where or as whom it was read: "administrator", "organization-wide", a workspace. */
  scope?: (entry: ReviewEntry) => string;
  scopeLabel?: string;
};

/** Who opened which chats, when, and how many answers they were shown; and who deleted which, when. Words only: nothing
 *  rests on colour. */
export function ReviewEntries({ entries, label, kind, scope, scopeLabel = "Opened as" }: Props) {
  return (
    <ul className="review-entries" aria-label={label}>
      {entries.map((entry) => {
        const deleted = isDeletion(entry);
        return (
          <li key={entry.id} className="review-entry">
            <strong>{deleted ? deletedByText(entry) : reviewerText(entry)}</strong>
            <dl>
              {kind === "log" && <div><dt>Chat of</dt><dd>{memberText(entry)}</dd></div>}
              {scope && <div><dt>{deleted ? (kind === "mine" ? "Deleted as" : "Where") : scopeLabel}</dt><dd>{scope(entry)}</dd></div>}
              <div><dt>{deleted ? "Deleted" : "Opened"}</dt><dd><time dateTime={entry.viewed_at}>{whenText(entry.viewed_at)}</time></dd></div>
              <div><dt>{deleted ? "It had" : "Shown"}</dt><dd>{deleted ? answersText(entry.turns_shown) : turnsShownText(entry.turns_shown)}</dd></div>
            </dl>
          </li>
        );
      })}
    </ul>
  );
}
