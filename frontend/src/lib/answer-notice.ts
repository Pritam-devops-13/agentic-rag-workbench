/** What to tell a person when an answer is not whole. The API's `done` event says so in `incomplete`: "empty" (the model
 *  wrote no text, which a model that thinks first can do when the thinking uses up its whole length limit) or "length"
 *  (it stopped at the limit, mid-sentence). The page itself sets "interrupted" when the stream broke off after part of the
 *  answer had been shown (an `error` event with `interrupted: true`). Anything else, or nothing, is a whole answer and gets no
 *  note. */
export function incompleteNotice(incomplete: unknown, cap?: unknown): string | null {
  const limit = typeof cap === "number" && Number.isFinite(cap) && cap > 0 ? ` of ${cap} tokens` : "";
  if (incomplete === "empty") {
    return `The model returned no text. It may have used its whole length limit${limit} thinking before it wrote. Try again, or choose another model or reply style.`;
  }
  if (incomplete === "length") {
    return `This answer was cut off at its length limit${limit}. Ask it to continue, or choose a reply style with more room.`;
  }
  if (incomplete === "interrupted") {
    return "The answer was cut off before it finished. What arrived is kept above. Ask again for a complete answer (it may read differently).";
  }
  return null;
}

/** The `incomplete` value of a `done` event as the page keeps it: only the two reasons the API sends, else null. ("interrupted"
 *  is never sent in a `done`: the page sets it itself, so a stray one there is not believed.) */
export function incompleteReason(value: unknown): "empty" | "length" | null {
  return value === "empty" || value === "length" ? value : null;
}
