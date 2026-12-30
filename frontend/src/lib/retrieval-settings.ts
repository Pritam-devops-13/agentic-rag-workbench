import type { RetrievalOptions } from "@/lib/types";

/** What a person can set to tune how documents are found, in plain words.
 *
 *  Two kinds, kept apart on screen because they act at different times:
 *  - How a document is split into passages ("Passage length" and "Overlap"). Chosen before an upload and applied to the files
 *    uploaded next; a document already indexed keeps the splitting it was uploaded with.
 *  - How a question searches ("Passages to use" and "Minimum match"). Chosen per person and sent with each question.
 *
 *  The limits (and why they are what they are) belong to the server, which refuses anything outside them
 *  (src/ai_engineer_lab/core/splitting.py); the screen reads them from GET /rag/retrieval-options and uses them here so a slider can
 *  never offer a value the server would turn away. */

const number = new Intl.NumberFormat("en-US");
export const n = (value: number): string => number.format(value);

export const isOptions = (value: unknown): value is RetrievalOptions => {
  if (typeof value !== "object" || value === null) return false;
  const found = value as Record<string, unknown>;
  return ["chunk_size_default", "chunk_size_min", "chunk_size_max", "chunk_overlap_default", "max_overlap_share", "recommended_overlap_min", "recommended_overlap_max", "chars_per_token", "top_k_default", "top_k_max"]
    .every((key) => typeof found[key] === "number" && Number.isFinite(found[key] as number));
};

// ── how a document is split ────────────────────────────────────────────────────────────────────────────────────────────────

/** A way of cutting a document: how long each passage is, and how much of the end of one is repeated at the start of the next. Both in
 *  characters, which is what the server cuts by. */
export type Cut = { size: number; overlap: number };

export const SIZE_STEP = 50;
export const OVERLAP_STEP = 10;

export const defaultCut = (options: RetrievalOptions): Cut => ({ size: options.chunk_size_default, overlap: options.chunk_overlap_default });
export const sameCut = (a: Cut, b: Cut): boolean => a.size === b.size && a.overlap === b.overlap;

/** The most overlap a passage of this length may have: a quarter of it (the server's rule, in characters, rounded down). */
export const maxOverlap = (size: number, options: RetrievalOptions): number => Math.floor(size * options.max_overlap_share + 1e-9);

const percent = (share: number): number => Math.round(share * 100);

/** Why the server would refuse this cut, in its own words, or null when it would take it. */
export function problemWith(cut: Cut, options: RetrievalOptions): string | null {
  if (!Number.isInteger(cut.size) || !Number.isInteger(cut.overlap)) return "Passage length and overlap must be whole numbers.";
  if (cut.size < options.chunk_size_min || cut.size > options.chunk_size_max) return `Passage length must be between ${n(options.chunk_size_min)} and ${n(options.chunk_size_max)} characters.`;
  if (cut.overlap < 0) return "Overlap cannot be negative.";
  if (cut.overlap > maxOverlap(cut.size, options)) return `Overlap can be at most ${percent(options.max_overlap_share)}% of the passage length: ${n(maxOverlap(cut.size, options))} characters for passages of ${n(cut.size)}.`;
  return null;
}

/** The nearest cut a pair of sliders can show and the server accepts. A range input whose value is off its step makes the browser call
 *  the whole form invalid, so every value is put on a step first; the overlap is cut back when a shorter passage lowers its ceiling. */
export function clampCut(cut: Cut, options: RetrievalOptions): Cut {
  const { chunk_size_min: min, chunk_size_max: max } = options;
  const stepped = min + Math.round((Math.min(max, Math.max(min, cut.size)) - min) / SIZE_STEP) * SIZE_STEP;
  const size = Math.min(max, stepped);
  const ceiling = maxOverlap(size, options);
  let overlap = Math.round(Math.min(ceiling, Math.max(0, cut.overlap)) / OVERLAP_STEP) * OVERLAP_STEP;
  if (overlap > ceiling) overlap = Math.floor(ceiling / OVERLAP_STEP) * OVERLAP_STEP;
  return { size, overlap };
}

/** Overlap as a share of the passage, to one decimal ("12.5"). */
export const overlapPercent = (cut: Cut): number => Math.round((cut.overlap / cut.size) * 1000) / 10;

export const approxTokens = (characters: number, options: RetrievalOptions): number => Math.ceil(characters / options.chars_per_token);
/** Words, which people know, from tokens, which they do not (about three quarters of a word each). */
export const approxWords = (characters: number, options: RetrievalOptions): number => Math.round((approxTokens(characters, options) * 0.75) / 10) * 10;

/** One line saying what a cut means, so the numbers are never the only thing on screen. */
export function describeCut(cut: Cut, options: RetrievalOptions): string {
  const length = `Passages of about ${n(cut.size)} characters (about ${n(approxTokens(cut.size, options))} tokens, ${n(approxWords(cut.size, options))} words)`;
  return cut.overlap === 0 ? `${length}, with no overlap.` : `${length}, with ${n(cut.overlap)} characters (${overlapPercent(cut)}%) repeated at each boundary.`;
}

/** Guidance, not a rule: the server accepts up to a quarter, the usual advice is 10 to 20 percent. Null when the choice needs none. */
export function overlapAdvice(cut: Cut, options: RetrievalOptions): string | null {
  const share = cut.overlap / cut.size;
  const low = percent(options.recommended_overlap_min);
  const high = percent(options.recommended_overlap_max);
  if (cut.overlap === 0) return "With no overlap, a sentence that falls on a boundary is cut in two between passages. That can suit short, self-contained passages.";
  if (share > options.recommended_overlap_max + 1e-9) return `Above ${high}%, passages mostly repeat each other: more to store and search, and near-copies compete for the same few places in an answer. ${low} to ${high}% is the usual range.`;
  if (share < options.recommended_overlap_min - 1e-9) return `Below ${low}%, an idea that spans a boundary may be split. ${low} to ${high}% is the usual range.`;
  return null;
}

export type SplitPresetId = "standard" | "short" | "long" | "custom";

/** Quick settings; the sliders stay available for anything between. "Standard" is whatever the server does by default. */
export const SPLIT_PRESETS: Array<{ id: Exclude<SplitPresetId, "standard" | "custom">; label: string; hint: string; cut: Cut }> = [
  { id: "short", label: "Shorter passages", hint: "Pinpoints facts. More, smaller passages to search.", cut: { size: 600, overlap: 90 } },
  { id: "long", label: "Longer passages", hint: "More context in each passage. Fewer, broader ones.", cut: { size: 2400, overlap: 300 } }
];
export const STANDARD_SPLIT = { label: "Standard", hint: "The server's own splitting: a good starting point for most documents." };

/** Which quick setting the choice is, or "custom" when it is none of them. `null` (nothing chosen) is the standard. */
export function activePreset(choice: Cut | null, options: RetrievalOptions): SplitPresetId {
  if (choice === null || sameCut(choice, defaultCut(options))) return "standard";
  return SPLIT_PRESETS.find((preset) => sameCut(clampCut(preset.cut, options), choice))?.id ?? "custom";
}

/** What the splitting chip says: the quick setting's name, or the numbers for a custom cut. */
export function splitChipLabel(choice: Cut | null, options: RetrievalOptions): string {
  const preset = activePreset(choice, options);
  if (preset === "standard") return STANDARD_SPLIT.label;
  if (preset === "custom") return `Custom · ${n(choice!.size)} / ${n(choice!.overlap)}`;
  return SPLIT_PRESETS.find((item) => item.id === preset)!.label;
}

/** The fields to add to an upload. Nothing for the standard: the server applies its own, and bytes already indexed under it stay
 *  "unchanged". Both fields otherwise (the server refuses one alone). */
export function splittingFields(choice: Cut | null, options: RetrievalOptions | null): { chunk_size?: number; chunk_overlap?: number } {
  if (choice === null || options === null || sameCut(choice, defaultCut(options))) return {};
  return { chunk_size: choice.size, chunk_overlap: choice.overlap };
}

/** A remembered cut, checked against what the server takes now: anything that does not fit (or is the standard) becomes null. */
export function parseCut(raw: string | null, options: RetrievalOptions): Cut | null {
  try {
    const found = raw ? (JSON.parse(raw) as { size?: unknown; overlap?: unknown }) : null;
    if (!found || typeof found.size !== "number" || typeof found.overlap !== "number") return null;
    const cut = { size: found.size, overlap: found.overlap };
    if (problemWith(cut, options) !== null) return null;
    const stepped = clampCut(cut, options);
    return sameCut(stepped, defaultCut(options)) ? null : stepped;
  } catch { return null; }
}

/** What a version says about how it was split, for the version list. Older versions were not recorded. */
export const splitLabel = (size: number | null | undefined, overlap: number | null | undefined): string =>
  typeof size === "number" && typeof overlap === "number" ? `Split in ${n(size)}-character passages, ${n(overlap)} overlap` : "Splitting not recorded";

// ── how a question searches ────────────────────────────────────────────────────────────────────────────────────────────────

/** How many passages a question uses, and the least a passage must match to be used (a percentage: the share of the question's words it
 *  contains). 0 is off. */
export type SearchChoice = { topK: number; minMatch: number };

export const MIN_MATCH_STEP = 5;

export const defaultSearch = (options: RetrievalOptions): SearchChoice => ({ topK: options.top_k_default, minMatch: 0 });
export const sameSearch = (a: SearchChoice, b: SearchChoice): boolean => a.topK === b.topK && a.minMatch === b.minMatch;

export function clampSearch(choice: SearchChoice, options: RetrievalOptions): SearchChoice {
  const topK = Math.min(options.top_k_max, Math.max(1, Math.round(choice.topK)));
  const minMatch = Math.min(100, Math.max(0, Math.round(choice.minMatch / MIN_MATCH_STEP) * MIN_MATCH_STEP));
  return { topK, minMatch };
}

/** The fields to add to a question. Nothing that is left at its default. */
export function searchFields(choice: SearchChoice | null, options: RetrievalOptions | null): { top_k?: number; min_score?: number } {
  if (choice === null || options === null) return {};
  return {
    ...(choice.topK !== options.top_k_default ? { top_k: choice.topK } : {}),
    ...(choice.minMatch > 0 ? { min_score: choice.minMatch / 100 } : {})
  };
}

export function parseSearch(raw: string | null, options: RetrievalOptions): SearchChoice | null {
  try {
    const found = raw ? (JSON.parse(raw) as { topK?: unknown; minMatch?: unknown }) : null;
    if (!found || typeof found.topK !== "number" || typeof found.minMatch !== "number" || !Number.isFinite(found.topK) || !Number.isFinite(found.minMatch)) return null;
    const choice = clampSearch({ topK: found.topK, minMatch: found.minMatch }, options);
    return sameSearch(choice, defaultSearch(options)) ? null : choice;
  } catch { return null; }
}

export const minMatchLabel = (minMatch: number): string => (minMatch === 0 ? "Off" : `${minMatch}%`);

/** The chip's short summary: "5 passages", or "8 passages · at least 40%". */
export function searchSummary(choice: SearchChoice | null, options: RetrievalOptions): string {
  const { topK, minMatch } = choice ?? defaultSearch(options);
  return `${topK} ${topK === 1 ? "passage" : "passages"}${minMatch > 0 ? ` · at least ${minMatch}%` : ""}`;
}

/** The most tokens of passages one question sends the model, at the standard passage length (passages are never longer than the
 *  length they were split at, so this is the ceiling for documents split that way). */
export const passageTokens = (topK: number, options: RetrievalOptions): number => topK * approxTokens(options.chunk_size_default, options);

/** What a minimum match does, in words, for the value on the slider. */
export function minMatchHint(minMatch: number): string {
  if (minMatch === 0) return "Off: the best passages found are used, however little they match. A question the documents cannot answer still sends them to the model.";
  return `Passages that contain fewer than ${minMatch}% of your question's words are left out, which saves their tokens. If none are left, no answer is written. It counts shared words, not meaning, so a passage that says the same thing in other words can be left out.`;
}

/** The note under an answer when a minimum match left passages out. Null when it left none out. */
export function setAsideNote(count: unknown): string | null {
  if (typeof count !== "number" || !Number.isInteger(count) || count < 1) return null;
  return `${n(count)} ${count === 1 ? "passage" : "passages"} below your minimum match ${count === 1 ? "was" : "were"} left out.`;
}
