import { ApiError } from "@/lib/api";

/** Channels: a shared conversation inside a workspace. Every message is a question put to the workspace's documents,
 *  answered with citations, and kept in the channel so the other members can read it. */

export const TITLE_MAX = 80;
export const QUESTION_MAX = 4000;
/** How many messages one request asks for. */
export const PAGE_SIZE = 100;
/** How often an open channel asks for what is new, while the tab is visible. */
export const POLL_MS = 5000;
/** How far from the bottom (in pixels) the reader may be and still count as "at the bottom". */
export const BOTTOM_SLACK = 80;

export type Workspace = {
  id: string;
  name: string;
  description: string;
  collection_count: number;
  /** The auto-created "Watched files" collection: what an administrator drops into the workspace's watch folder is indexed into it. */
  watch_collection_id?: string | null;
  /** The S3 key prefix administrators drop files into (workspaces/<tenant>/<id>/watch/); the server sends it to administrators only. */
  watch_folder?: string | null;
  /** What the caller may do with the workspace. Starting a channel takes `edit`. */
  can?: { edit: boolean; manage: boolean } | null;
};

export type ChannelCan = { ask: boolean; manage: boolean };

export type Channel = {
  id: string;
  project_id: string;
  title: string;
  message_count: number;
  created_at: string;
  updated_at: string;
  /** Null in lists; only the transcript says what the caller may do. */
  can: ChannelCan | null;
};

export type ChannelCitation = {
  filename: string;
  location: string;
  document_id: string | null;
  version: number | null;
  page_number: number | null;
  /** Whether the answer refers to this passage by its number. Absent on an answer saved before the server said so. */
  cited?: boolean | null;
};

export type ChannelMessage = {
  seq: number;
  role: "user" | "assistant";
  content: string;
  created_at: string;
  /** Who asked; an answer has none, and a question loses it when its author's data is erased. */
  author_email: string | null;
  model: string | null;
  citations: ChannelCitation[];
};

export type ChannelTranscript = { channel: Channel; messages: ChannelMessage[]; has_more: boolean };

export type AskResult = {
  answer: string;
  model: string;
  citations: Array<ChannelCitation & { chunk_id?: string; excerpt?: string; score?: number }>;
  collections_searched?: number | null;
  guardrails?: Record<string, unknown> | null;
  /** False when the answer could not be saved in the channel: the asker has it, the others will not. */
  history_saved: boolean;
  question_seq: number | null;
  answer_seq: number | null;
};

// ── messages ─────────────────────────────────────────────────────────────────

/** The highest sequence number in `messages` (0 for none): what to ask `after_seq` for to get only what is newer. */
export function highestSeq(messages: ChannelMessage[]): number {
  return messages.reduce((top, message) => Math.max(top, message.seq), 0);
}

/** Two lists of messages as one, oldest first, one row per `seq`. Where both have a `seq` the incoming one wins, so the
 *  stored version of a message replaces the copy shown while the request was on its way. */
export function mergeMessages(current: ChannelMessage[], incoming: ChannelMessage[]): ChannelMessage[] {
  const bySeq = new Map<number, ChannelMessage>();
  for (const message of current) bySeq.set(message.seq, message);
  for (const message of incoming) bySeq.set(message.seq, message);
  return [...bySeq.values()].sort((a, b) => a.seq - b.seq);
}

/** The question and answer the asker has just been given, as messages, so they show at once. The stored versions
 *  (with the real time and author) replace them by `seq` when the transcript is next read. Null when the server kept nothing. */
export function askedPair(question: string, result: AskResult, askerEmail: string | null, now: Date = new Date()): ChannelMessage[] | null {
  if (!result.history_saved || result.question_seq === null || result.answer_seq === null) return null;
  const at = now.toISOString();
  return [
    { seq: result.question_seq, role: "user", content: question, created_at: at, author_email: askerEmail, model: null, citations: [] },
    { seq: result.answer_seq, role: "assistant", content: result.answer, created_at: at, author_email: null, model: result.model, citations: sourcesOf(result) }
  ];
}

/** Only what a channel stores of a citation: the file, where in it, which document and version, and whether the answer cites it.
 *  No excerpts. Every passage is kept, in order, because the answer's own "[2]" is a position in the list. */
export function sourcesOf(result: Pick<AskResult, "citations">): ChannelCitation[] {
  return result.citations.map(({ filename, location, document_id, version, page_number, cited }) => ({
    filename,
    location: location ?? "",
    document_id: document_id ?? null,
    version: version ?? null,
    page_number: page_number ?? null,
    ...(cited == null ? {} : { cited })
  }));
}

/** One compact source line: "[1] report.pdf · Page 3 · v2". A page wins over the free-text location. */
export function citationLine(citation: ChannelCitation, index: number): string {
  const where = citation.page_number ? `Page ${citation.page_number}` : citation.location?.trim();
  return [`[${index + 1}] ${citation.filename}`, where, citation.version ? `v${citation.version}` : null].filter(Boolean).join(" · ");
}

/** Who asked, in words. An erased author leaves the question without an address. */
export function authorLabel(email: string | null | undefined): string {
  return email?.trim() || "A former member";
}

export function avatarLetter(email: string | null | undefined): string {
  return email?.trim()[0]?.toUpperCase() ?? "?";
}

/** The title, trimmed, when it is a valid one (1 to 80 characters); null otherwise. */
export function validTitle(value: string): string | null {
  const title = value.trim();
  return title.length >= 1 && title.length <= TITLE_MAX ? title : null;
}

/** The question, trimmed, when it can be sent (1 to 4000 characters); null otherwise. */
export function validQuestion(value: string): string | null {
  const question = value.trim();
  return question.length >= 1 && question.length <= QUESTION_MAX ? question : null;
}

/** Whether a scrolled box shows (nearly) its end, so new messages should keep it there. */
export function isNearBottom(box: { scrollTop: number; clientHeight: number; scrollHeight: number }, slack: number = BOTTOM_SLACK): boolean {
  return box.scrollHeight - box.scrollTop - box.clientHeight <= slack;
}

// ── requests ─────────────────────────────────────────────────────────────────

/** `GET /channels/{id}` with its paging parameters: `afterSeq` for only what is newer, `beforeSeq` for older. */
export function transcriptPath(channelId: string, options: { limit?: number; beforeSeq?: number; afterSeq?: number } = {}): string {
  const params = new URLSearchParams({ limit: String(options.limit ?? PAGE_SIZE) });
  if (options.beforeSeq !== undefined) params.set("before_seq", String(options.beforeSeq));
  if (options.afterSeq !== undefined) params.set("after_seq", String(options.afterSeq));
  return `/channels/${encodeURIComponent(channelId)}?${params}`;
}

// ── the address ──────────────────────────────────────────────────────────────

/** What is open, kept in the address (`?workspace=&channel=`) so a link shows the same channel. */
export type ChannelsState = { workspace: string | null; channel: string | null };

export function parseChannelsState(params: { get(name: string): string | null }): ChannelsState {
  return { workspace: params.get("workspace")?.trim() || null, channel: params.get("channel")?.trim() || null };
}

/** The query string ("?workspace=a&channel=b", or "" for nothing chosen). A channel without a workspace is dropped. */
export function channelsQuery(state: ChannelsState): string {
  const params = new URLSearchParams();
  if (state.workspace) {
    params.set("workspace", state.workspace);
    if (state.channel) params.set("channel", state.channel);
  }
  const text = params.toString();
  return text ? `?${text}` : "";
}

// ── errors ───────────────────────────────────────────────────────────────────

export type ChannelAction = "workspaces" | "channels" | "open" | "create" | "ask" | "rename" | "delete";

export type ChannelFailureKind =
  /** The deployment has no workspaces (503 on the list of workspaces). */
  | "disabled"
  /** Not there, or the caller is not in it: the same words either way. */
  | "not_found"
  /** The asked question found no relevant passage. */
  | "no_context"
  | "full"
  | "no_documents"
  /** The guardrails refused the question. */
  | "blocked"
  | "forbidden"
  | "invalid"
  | "unavailable"
  | "other";

export type ChannelFailure = { kind: ChannelFailureKind; message: string };

const NOT_IN_CHANNEL = "This channel was not found, or you are not in it.";
const NOT_IN_WORKSPACE = "This workspace was not found, or you do not have access to it.";

/** What to tell the person when a request failed. Only the server's own words for a blocked question are passed on;
 *  everything else is ours, so an upstream message never reaches the screen. */
export function describeChannelError(error: unknown, action: ChannelAction): ChannelFailure {
  if (!(error instanceof ApiError)) return { kind: "other", message: "Could not reach the server. Check your connection and try again." };
  const { status } = error;
  const detail = error.message.trim();

  if (status === 503) {
    if (action === "workspaces") return { kind: "disabled", message: "Workspaces are not enabled on this deployment." };
    return { kind: "unavailable", message: action === "ask" ? "The question could not be answered right now. Try again later." : "Channels are temporarily unavailable. Try again in a moment." };
  }
  if (status === 404) {
    if (action === "ask" && /relevant context/i.test(detail)) return { kind: "no_context", message: "No relevant passage was found in this workspace's documents for that question. Try putting it differently." };
    return { kind: "not_found", message: action === "channels" || action === "create" || action === "workspaces" ? NOT_IN_WORKSPACE : NOT_IN_CHANNEL };
  }
  if (status === 403) {
    const message = { create: "You may not start channels in this workspace.", ask: "You may not ask questions in this channel.", rename: "Only a workspace owner may rename a channel.", delete: "Only a workspace owner may delete a channel." }[action as "create" | "ask" | "rename" | "delete"];
    return { kind: "forbidden", message: message ?? "You do not have permission to do that." };
  }
  if (status === 409 && action === "ask") {
    return /no documents/i.test(detail)
      ? { kind: "no_documents", message: "This workspace has no documents you may read, so there is nothing to ask about yet." }
      : { kind: "full", message: "This channel is full. Start a new channel to keep asking." };
  }
  if (status === 422) {
    if (action === "ask") return { kind: "blocked", message: detail || "This question was blocked by the guardrails." };
    return { kind: "invalid", message: `A title is 1 to ${TITLE_MAX} characters.` };
  }
  if (status === 429) return { kind: "unavailable", message: "Too many requests. Wait a moment and try again." };
  if (status >= 500) return { kind: "unavailable", message: "The server had a problem. Try again in a moment." };
  return { kind: "other", message: detail || "That could not be done." };
}
