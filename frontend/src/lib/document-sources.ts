/** What an answer to a question about documents stands on.
 *
 *  The server returns every passage the model was shown, numbered 1..n in the order it was given them, and marks the ones the
 *  answer cites (`cited`). Listing them all under "Sources" would claim support the answer does not have, so a screen shows the
 *  cited ones as the sources and keeps the rest apart, labelled as only searched. A passage keeps the number it had, because
 *  that number is what the answer's own "[2]" refers to. */

export type SourceSlot<T> = { number: number; source: T };

export type SourceView<T> = {
  /** The passages under the main heading. */
  listed: SourceSlot<T>[];
  /** "Sources" when the answer cites passages; "Searched" when it cites none of them. */
  heading: "Sources" | "Searched";
  /** Said under "Searched", so a list of passages the answer does not use is not read as its support. */
  note: string | null;
  /** Passages that were searched and the answer does not cite: shown collapsed, under their own label. */
  alsoSearched: SourceSlot<T>[];
};

export const NONE_CITED_NOTE = "None of these passages is cited in the answer.";

export function viewSources<T extends { cited?: boolean | null }>(sources: T[]): SourceView<T> {
  const numbered = sources.map((source, index) => ({ number: index + 1, source }));
  // Nothing says which passages are cited (a saved answer from before the server marked them): show the list as it always was.
  if (numbered.every(({ source }) => source.cited == null)) {
    return { listed: numbered, heading: "Sources", note: null, alsoSearched: [] };
  }
  const cited = numbered.filter(({ source }) => source.cited === true);
  if (cited.length === 0) {
    return { listed: numbered, heading: "Searched", note: NONE_CITED_NOTE, alsoSearched: [] };
  }
  return { listed: cited, heading: "Sources", note: null, alsoSearched: numbered.filter(({ source }) => source.cited !== true) };
}
