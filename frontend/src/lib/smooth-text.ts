/** How a streaming answer is paced on screen.
 *
 *  Text reaches the page in uneven pieces: a few words at a time, or, after a long wait, the whole answer in one burst.
 *  Painted as it comes, a burst is a jump. `revealStep` takes the text to show from how many characters are already
 *  shown: each frame it shows a share of what is still waiting, so a small backlog types out gently (at least one
 *  character a frame) and a large one is cleared in about a second, never longer. It adds no delay beyond that. */
export const REVEAL_TAU_MS = 140; // the waiting text shrinks by 1/e every this many milliseconds

/** How many characters of `text` to show after a frame of `dtMs` milliseconds, when `shown` are showing now. */
export function revealStep(shown: number, text: string, dtMs: number): number {
  const total = text.length;
  const backlog = total - shown;
  if (backlog <= 0) return total;
  const share = 1 - Math.exp(-Math.max(dtMs, 0) / REVEAL_TAU_MS);
  let next = Math.min(total, shown + Math.max(1, Math.ceil(backlog * share)));
  // Never stop between the two halves of a surrogate pair (an emoji): half of one paints as a broken character.
  if (next < total) {
    const code = text.charCodeAt(next - 1);
    if (code >= 0xd800 && code <= 0xdbff) next += 1;
  }
  return next;
}
