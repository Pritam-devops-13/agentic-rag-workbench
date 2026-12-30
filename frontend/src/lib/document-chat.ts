import { incompleteNotice, incompleteReason } from "@/lib/answer-notice";
import { formatTokens } from "@/lib/org-usage";
import { setAsideNote } from "@/lib/retrieval-settings";
import { PRESETS, type StyleName } from "@/lib/reply-style";
import type { RagAnswer, StoredMessage } from "@/lib/types";

/** A passage an answer drew on. A live answer carries the passage text (`excerpt`); one read back from a saved conversation does
 *  not, because the server keeps which documents and pages an answer used, not their text. */
export type DocumentCitation = {
  filename: string;
  location: string;
  page_number: number | null;
  version: number | null;
  document_id?: string | null;
  /** Whether the answer refers to the passage by its number. Absent on an answer from before the server said so. */
  cited?: boolean;
  chunk_id?: string;
  excerpt?: string;
  score?: number;
};

/** What one answer used. Each part is null when it was not reported (a provider that sends no usage), never a made-up zero. */
export type DocumentUsage = {
  input_tokens: number | null;
  output_tokens: number | null;
  total_tokens: number | null;
  latency_s: number | null;
};

/** One question to the documents and its answer: what the Documents screen shows, live or read back from History. */
export type DocumentTurn = {
  /** Unique within the screen; React's key. */
  key: string;
  question: string;
  answer: string;
  citations: DocumentCitation[];
  /** The model that answered, as the server named it; null when it was not recorded. */
  model: string | null;
  /** What the answer used; null when nothing was reported (an answer saved before the server kept it, or a provider with no usage). */
  usage: DocumentUsage | null;
  /** The reply style it was written in; null for the standard answer (and for one saved before styles). */
  style: StyleName | null;
  /** What to tell the reader about this answer, already in words: that it was cut off or empty, or that the model did not take a
   *  setting. Empty for a whole answer written as asked. */
  notes: string[];
  /** A follow-up as the server understood it once the conversation was taken into account; null when the question needed no help. */
  understoodAs: string | null;
};

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === "object" && value !== null && !Array.isArray(value);
const orNull = (value: unknown): number | null => (typeof value === "number" && Number.isFinite(value) ? value : null);

/** The usage in a response or in a saved answer's metadata (JSON the server stored, so nothing in it is trusted). Null when it
 *  holds no token count at all: an answer that reports only a time says nothing about tokens, so it shows no usage. */
export function usageFrom(source: unknown): DocumentUsage | null {
  if (!isRecord(source)) return null;
  const usage = {
    input_tokens: orNull(source.input_tokens),
    output_tokens: orNull(source.output_tokens),
    total_tokens: orNull(source.total_tokens),
    latency_s: orNull(source.latency_s)
  };
  return usage.total_tokens === null && usage.input_tokens === null && usage.output_tokens === null ? null : usage;
}

/** A style name the server sent, or null: only the four it knows are believed, so a label is never made up for anything else. */
export function styleFrom(value: unknown): StyleName | null {
  return PRESETS.find((item) => item.name === value)?.name ?? null;
}

const IGNORED_NOTES: Record<string, string> = {
  top_p: "Variety of wording was not applied: this model accepts only one of creativity and variety.",
  temperature: "Creativity was not applied: this model sets its own.",
  max_tokens: "Reply length was not applied: this model takes no limit."
};

/** What to tell the reader about an answer that is not whole, or that the model did not write as asked. `cap` is the length limit
 *  in force when the server named it (a saved answer does not carry it). */
function notesFor(incomplete: unknown, ignored: unknown, cap?: unknown): string[] {
  const whole = incompleteNotice(incompleteReason(incomplete), cap);
  const left = Array.isArray(ignored) ? ignored.filter((name): name is string => typeof name === "string" && name in IGNORED_NOTES) : [];
  return [...(whole ? [whole] : []), ...left.map((name) => IGNORED_NOTES[name])];
}

/** Where the search for a follow-up looked, in words: the conversation's own files (and, when other documents matched too, those as
 *  well), or (when the files held nothing relevant) everything. Nothing for a question that was searched across everything from
 *  the start. */
function focusNotes(searchedIn: unknown, missed: unknown, widened: unknown): string[] {
  const files = Array.isArray(searchedIn) ? searchedIn.filter((name): name is string => typeof name === "string" && name !== "") : [];
  if (files.length && widened === true) return [`Searched this chat's documents first (${files.join(", ")}) and added other documents that also matched.`];
  if (files.length) return [`Searched only in this chat's documents: ${files.join(", ")}.`];
  return missed === true ? ["Nothing relevant in this chat's documents, so all your documents were searched."] : [];
}

const setAsideNotes = (count: unknown): string[] => { const note = setAsideNote(count); return note ? [note] : []; };

const understood = (value: unknown): string | null => (typeof value === "string" && value.trim() !== "" ? value : null);

export function turnFromAnswer(key: string, question: string, answer: RagAnswer): DocumentTurn {
  return {
    key, question, answer: answer.answer, citations: answer.citations, model: answer.model || null, usage: usageFrom(answer),
    style: styleFrom(answer.style),
    notes: [...notesFor(answer.incomplete, answer.style_ignored, answer.output_cap), ...focusNotes(answer.searched_in, answer.focus_missed, answer.widened), ...setAsideNotes(answer.set_aside)],
    understoodAs: understood(answer.understood_as)
  };
}

/** How many of a conversation's latest answers, and how many files, the next follow-up is searched in first. The server reads the
 *  same rule from what it saved (src/ai_engineer_lab/rag/thread_focus.py: FOCUS_TURNS, FOCUS_DOCUMENTS); keep the two together. */
export const FOCUS_TURNS = 3;
export const FOCUS_DOCUMENTS = 5;

export type FocusDocument = { id: string; filename: string };

/** The files the conversation's latest answers stood on, most recent first: where the next follow-up is searched first. An answer
 *  counts the passages it cited (all of them, for one saved before the server said which). Only what the screen is showing, so
 *  this is what the person is told; the server decides from its own record, never from this. */
export function focusDocuments(turns: DocumentTurn[]): FocusDocument[] {
  const found = new Map<string, FocusDocument>();
  for (const turn of [...turns.slice(-FOCUS_TURNS)].reverse()) {
    for (const item of turn.citations) {
      if (item.cited === false || typeof item.document_id !== "string" || item.document_id === "") continue;
      if (!found.has(item.document_id)) found.set(item.document_id, { id: item.document_id, filename: item.filename });
    }
  }
  return [...found.values()].slice(0, FOCUS_DOCUMENTS);
}

/** "a.pdf, b.pdf and 2 more": the files, shortened so a long list does not fill the line. */
export function focusSummary(documents: FocusDocument[], shown = 3): string {
  const names = documents.slice(0, shown).map((item) => item.filename);
  const more = documents.length - names.length;
  return more > 0 ? `${names.join(", ")} and ${more} more` : names.join(", ");
}

/** The tokens an answer used: the total the provider reported, else sent plus written when both are known, else unknown. */
function tokensOf(usage: DocumentUsage | null): number | null {
  if (!usage) return null;
  if (usage.total_tokens !== null) return usage.total_tokens;
  return usage.input_tokens !== null && usage.output_tokens !== null ? usage.input_tokens + usage.output_tokens : null;
}

/** "123 tokens (80 sent, 43 written) · 2.1s": what an answer used, leaving out what was not reported. Null when there is nothing
 *  to say, so the screen shows no line instead of "0 tokens". */
export function usageLine(usage: DocumentUsage | null): string | null {
  if (!usage) return null;
  const total = tokensOf(usage);
  const split = usage.input_tokens !== null && usage.output_tokens !== null ? `${formatTokens(usage.input_tokens)} sent, ${formatTokens(usage.output_tokens)} written` : null;
  const parts = [
    total !== null ? `${formatTokens(total)} tokens${split ? ` (${split})` : ""}` : split,
    usage.latency_s !== null ? `${usage.latency_s}s` : null
  ].filter((part): part is string => part !== null);
  return parts.length ? parts.join(" · ") : null;
}

/** What a conversation used so far: how many of its answers reported usage, and their tokens added up. An answer that reported
 *  none is not counted, so the line never claims more than it knows. */
export function conversationUsage(turns: DocumentTurn[]): { answers: number; tokens: number } {
  let answers = 0;
  let tokens = 0;
  for (const turn of turns) {
    const used = tokensOf(turn.usage);
    if (used === null) continue;
    answers += 1;
    tokens += used;
  }
  return { answers, tokens };
}

/** The citations kept with a saved answer, tolerating anything unexpected in them (they are JSON the server stored). The order
 *  is kept, because the answer's own "[2]" is a position in this list. */
export function citationsFrom(value: unknown): DocumentCitation[] {
  if (!Array.isArray(value)) return [];
  return value.filter(isRecord).filter((item) => typeof item.filename === "string" && item.filename !== "").map((item) => ({
    filename: item.filename as string,
    location: typeof item.location === "string" ? item.location : "document",
    page_number: orNull(item.page_number),
    version: orNull(item.version),
    ...(typeof item.document_id === "string" ? { document_id: item.document_id } : {}),
    ...(typeof item.cited === "boolean" ? { cited: item.cited } : {})
  }));
}

/** A saved conversation's messages, oldest first, as turns: each question with the answer after it. A question with no answer
 *  after it is dropped (the server saves the two together, so there is nothing to show). */
export function turnsFromMessages(messages: StoredMessage[]): DocumentTurn[] {
  const turns: DocumentTurn[] = [];
  for (let i = 0; i < messages.length; i++) {
    const question = messages[i];
    const answer = messages[i + 1];
    if (question.role !== "user" || !answer || answer.role !== "assistant") continue;
    const model = answer.metadata.model;
    turns.push({
      key: `seq-${answer.seq}`,
      question: question.content,
      answer: answer.content,
      citations: citationsFrom(answer.metadata.citations),
      model: typeof model === "string" && model ? model : null,
      usage: usageFrom(answer.metadata),
      style: styleFrom(answer.metadata.style),
      notes: [...notesFor(answer.metadata.incomplete, null), ...focusNotes(answer.metadata.searched_in, answer.metadata.focus_missed, answer.metadata.widened), ...setAsideNotes(answer.metadata.set_aside)],
      understoodAs: understood(answer.metadata.understood_as)
    });
    i += 1;
  }
  return turns;
}

/** What the server titles a conversation from its first question (one line, cut with an ellipsis), so a conversation just
 *  started can be named on screen before its stored title is read back. */
export function titleFrom(question: string, limit = 80): string {
  const line = question.split(/\s+/).filter(Boolean).join(" ");
  return line.length <= limit ? line : `${line.slice(0, limit - 1).trimEnd()}…`;
}
