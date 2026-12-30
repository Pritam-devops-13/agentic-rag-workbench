import type { Bookmark } from "@/lib/types";

/** Where the question of a just-saved turn is. The server saves a turn as its question and then its answer, one after the
 *  other, and the `done` event says where the answer went (`message_seq`), so the question is the message before it.
 *  Undefined when the turn was not saved (`history_saved: false`) or the server said nothing. */
export function questionSeqFromDone(data: Record<string, unknown>): number | undefined {
  const answer = data.message_seq;
  if (data.history_saved === false || typeof answer !== "number" || !Number.isInteger(answer) || answer < 2) return undefined;
  return answer - 1;
}

/** The bookmarks in the order they were asked, with this one added (or replaced, if its place is already there). */
export function withBookmark(list: Bookmark[], added: Bookmark): Bookmark[] {
  return [...list.filter((item) => item.seq !== added.seq), added].sort((a, b) => a.seq - b.seq);
}

export function withoutBookmark(list: Bookmark[], seq: number): Bookmark[] {
  return list.filter((item) => item.seq !== seq);
}

/** What the empty panel says. A chat that is not saved has nowhere to keep a bookmark, so that is said instead. */
export function bookmarksEmptyText(saved: boolean, willBeSaved: boolean): string {
  if (!saved && !willBeSaved) return "Bookmarks are kept with a saved chat. Turn on “Save to my history” to use them.";
  return "Bookmark a question with the bookmark button beside it to keep it here.";
}

/** The start of a question as a bookmark shows it, on one line: what is put in the list straight away, before the server's own
 *  excerpt comes back. The same cut the server makes (240 characters, then an ellipsis). */
export const EXCERPT_CHARS = 240;
export function excerptOf(text: string): string {
  const oneLine = text.split(/\s+/).filter(Boolean).join(" ");
  return oneLine.length <= EXCERPT_CHARS ? oneLine : `${oneLine.slice(0, EXCERPT_CHARS - 1).trimEnd()}…`;
}
