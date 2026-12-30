import { ApiError } from "@/lib/api";
import { formatDateTime } from "@/lib/format";

/** Chat review: what a member is told about who may read their chats, the log of who did, and the two screens that read
 *  them (a workspace owner's agent chats, an administrator's organization chats). Pure helpers: the paths, the words
 *  and the checks. The server has the last word on who may read what, and it logs every opening. */

/** How many rows one page asks for (the server allows 1 to 100). */
export const PAGE_SIZE = 25;

export type ReviewNotice = { enabled: boolean; text: string };

/** "opened": somebody read a chat. "deleted": an administrator deleted it (its text is gone; the entry keeps who, when and
 *  how many answers it had). An entry from a server that does not say is an opening. */
export type ReviewEntryAction = "opened" | "deleted";

/** One time somebody opened (or an administrator deleted) somebody's chat. `project_id` null means an administrator acting
 *  organization-wide. */
export type ReviewEntry = {
  id: string;
  reviewer_id: string;
  reviewer_name: string | null;
  reviewer_email: string | null;
  project_id: string | null;
  conversation_id: string;
  member_id: string;
  member_name: string | null;
  turns_shown: number;
  viewed_at: string;
  action?: ReviewEntryAction;
};

export const isDeletion = (entry: Pick<ReviewEntry, "action">): boolean => entry.action === "deleted";

/** A chat that has turns answered by a workspace's agents: who, which agents, how many answers. No text. */
export type WorkspaceChat = {
  conversation_id: string;
  member_id: string;
  member_name: string | null;
  member_email: string | null;
  agents: string[];
  turns: number;
  first_at: string;
  last_at: string;
};

export type AgentTurn = { seq: number; agent: string; question: string | null; answer: string; created_at: string };

export type WorkspaceChatDetail = {
  conversation_id: string;
  member_id: string;
  member_name: string | null;
  member_email: string | null;
  turns: AgentTurn[];
  notice: string;
};

/** A saved chat of anybody in the organization, as an administrator lists it. */
export type OrgChat = {
  conversation_id: string;
  member_id: string;
  member_name: string | null;
  member_email: string | null;
  title: string;
  messages: number;
  created_at: string;
  updated_at: string;
};

export type OrgMessage = { seq: number; role: "user" | "assistant"; content: string; agent: string | null; created_at: string };

export type OrgChatDetail = {
  conversation_id: string;
  member_id: string;
  member_name: string | null;
  member_email: string | null;
  title: string;
  messages: OrgMessage[];
  notice: string;
};

// ── paths ────────────────────────────────────────────────────────────────────

type Query = Record<string, string | number | null | undefined>;

/** `?a=1&b=2` with only the parameters that have a value, or nothing at all. */
export function queryString(params: Query): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== null && value !== undefined && value !== "") search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

export const NOTICE_PATH = "/chat-review/notice";
export const minePath = (offset = 0, limit = PAGE_SIZE): string => `/chat-reviews/mine${queryString({ limit, offset })}`;

const workspace = (projectId: string) => `/projects/${encodeURIComponent(projectId)}`;
export const workspaceChatsPath = (projectId: string, options: { member?: string; offset?: number; limit?: number } = {}): string =>
  `${workspace(projectId)}/agent-chats${queryString({ member: options.member, limit: options.limit ?? PAGE_SIZE, offset: options.offset ?? 0 })}`;
export const workspaceChatPath = (projectId: string, conversationId: string): string => `${workspace(projectId)}/agent-chats/${encodeURIComponent(conversationId)}`;
export const workspaceReviewsPath = (projectId: string, options: { offset?: number; limit?: number } = {}): string =>
  `${workspace(projectId)}/agent-chat-reviews${queryString({ limit: options.limit ?? PAGE_SIZE, offset: options.offset ?? 0 })}`;

export const orgChatsPath = (options: { member?: string; offset?: number; limit?: number } = {}): string =>
  `/org/chats${queryString({ member: options.member, limit: options.limit ?? PAGE_SIZE, offset: options.offset ?? 0 })}`;
export const orgChatPath = (conversationId: string): string => `/org/chats/${encodeURIComponent(conversationId)}`;
/** An administrator deleting a chat is a DELETE to the same path as reading it. */
export const orgChatDeletePath = orgChatPath;
export const orgReviewsPath = (options: { member?: string; project?: string; offset?: number; limit?: number } = {}): string =>
  `/org/chat-reviews${queryString({ project: options.project, member: options.member, limit: options.limit ?? PAGE_SIZE, offset: options.offset ?? 0 })}`;

// ── the notice ───────────────────────────────────────────────────────────────

/** The notice's text when it is switched on and has something to say; null otherwise (and for anything that is not the
 *  shape the server sends), so a malformed answer shows nothing rather than something wrong. */
export function noticeText(raw: unknown): string | null {
  if (typeof raw !== "object" || raw === null) return null;
  const { enabled, text } = raw as Partial<ReviewNotice>;
  if (enabled !== true || typeof text !== "string") return null;
  return text.trim() || null;
}

// ── words ────────────────────────────────────────────────────────────────────

/** "Ada Lovelace (ada@example.com)", the name or the address alone, or the id when the person has neither. */
export function personLabel(name: string | null | undefined, email: string | null | undefined, id: string): string {
  const shownName = name?.trim();
  const shownEmail = email?.trim();
  if (shownName && shownEmail) return `${shownName} (${shownEmail})`;
  return shownName || shownEmail || id;
}

/** Who opened the chat: the name, or the address when there is no name. */
export const reviewerText = (entry: Pick<ReviewEntry, "reviewer_name" | "reviewer_email" | "reviewer_id">): string =>
  entry.reviewer_name?.trim() || entry.reviewer_email?.trim() || entry.reviewer_id;

export const memberText = (entry: Pick<ReviewEntry, "member_name" | "member_id">): string => entry.member_name?.trim() || entry.member_id;

export const workspaceChatMember = (chat: Pick<WorkspaceChat | OrgChat, "member_name" | "member_email" | "member_id">): string => personLabel(chat.member_name, chat.member_email, chat.member_id);

export const turnsShownText = (count: number): string => `${count} ${count === 1 ? "answer" : "answers"} shown`;
export const answersText = (count: number): string => `${count} ${count === 1 ? "answer" : "answers"}`;
export const messagesText = (count: number): string => `${count} ${count === 1 ? "message" : "messages"}`;

/** How an opening reads to the person whose chat it was: "administrator", or "owner of Finance". */
export function openedAsText(entry: Pick<ReviewEntry, "project_id">, workspaceNames: Record<string, string>): string {
  if (entry.project_id === null) return "administrator";
  const name = workspaceNames[entry.project_id]?.trim();
  return name ? `owner of ${name}` : "owner of a workspace";
}

/** Where an administrator's log says the reading happened: "organization-wide", or the workspace's name. */
export function logScopeText(entry: Pick<ReviewEntry, "project_id">, workspaceNames: Record<string, string>): string {
  if (entry.project_id === null) return "organization-wide";
  return workspaceNames[entry.project_id]?.trim() || entry.project_id;
}

export const workspaceNameMap = (workspaces: Array<{ id: string; name: string }>): Record<string, string> => Object.fromEntries(workspaces.map((item) => [item.id, item.name]));

export type PersonChoice = { id: string; label: string };

/** The people who appear in a list, once each and by name, for the member filter. */
export function peopleOf(rows: Array<Pick<WorkspaceChat | OrgChat, "member_id" | "member_name" | "member_email">>): PersonChoice[] {
  return mergePeople([], rows);
}

/** `known` plus anyone in `rows` who is not in it yet, sorted by name. The very same array when nobody is new, so a
 *  screen can keep the people it has seen (a filtered list shows only one) without a render loop. */
export function mergePeople(known: PersonChoice[], rows: Array<Pick<WorkspaceChat | OrgChat, "member_id" | "member_name" | "member_email">>): PersonChoice[] {
  const seen = new Set(known.map((person) => person.id));
  const added: PersonChoice[] = [];
  for (const row of rows) {
    if (seen.has(row.member_id)) continue;
    seen.add(row.member_id);
    added.push({ id: row.member_id, label: personLabel(row.member_name, row.member_email, row.member_id) });
  }
  return added.length === 0 ? known : [...known, ...added].sort((a, b) => a.label.localeCompare(b.label));
}

/** "Triage and Billing", "Triage, Billing and Legal"; "no agent" for none. */
export function agentsText(agents: string[]): string {
  if (agents.length === 0) return "No agent";
  if (agents.length === 1) return agents[0];
  return `${agents.slice(0, -1).join(", ")} and ${agents[agents.length - 1]}`;
}

/** "12 Oct 2026, 14:05" in the viewer's time zone; empty for a missing value. */
export const whenText = (value: string | null | undefined): string => formatDateTime(value);

/** "26 to 50": which rows a page shows, for the pager's words. */
export const rangeText = (offset: number, count: number): string => (count === 0 ? "" : `${offset + 1} to ${offset + count}`);

// ── errors ───────────────────────────────────────────────────────────────────

export type ReviewAction = "notice" | "mine" | "workspace-list" | "workspace-open" | "workspace-log" | "org-list" | "org-open" | "org-log" | "org-delete";
export type ReviewFailureKind = "forbidden" | "not_found" | "unavailable" | "other";
export type ReviewFailure = { kind: ReviewFailureKind; message: string };

const isOrg = (action: ReviewAction) => action.startsWith("org-");
const isOpening = (action: ReviewAction) => action.endsWith("-open");
const isDeleting = (action: ReviewAction) => action === "org-delete";

/** What to tell the person when a call failed. Opening a chat has its own wording: a 404 means nothing to show, and a 503
 *  means nothing was shown (so nothing has been read either). */
export function describeReviewError(error: unknown, action: ReviewAction): ReviewFailure {
  if (!(error instanceof ApiError)) return { kind: "other", message: "Could not reach the server. Check your connection and try again." };
  switch (error.status) {
    case 403:
      return { kind: "forbidden", message: isOrg(action) ? "Only an administrator may do that." : "Only an owner of this workspace may do that." };
    case 404:
      if (isDeleting(action)) return { kind: "not_found", message: "This chat is already gone, or it is not a personal chat. Go back to the list and refresh it." };
      return { kind: "not_found", message: isOpening(action) ? "There is nothing to show for this chat. It may have been deleted, or it has no answers from this workspace's agents." : "That workspace was not found." };
    case 503:
      // Deleting is logged first, so the server says why it did not happen: show its words.
      if (isDeleting(action)) return { kind: "unavailable", message: error.message.trim() || "The chat could not be deleted just now, and nothing was deleted. Try again in a moment." };
      return { kind: "unavailable", message: isOpening(action) ? "The chat could not be opened just now, and nothing was shown. Try again in a moment." : "This is temporarily unavailable. Try again in a moment." };
    case 429:
      return { kind: "unavailable", message: "Too many requests. Wait a moment and try again." };
    default:
      return error.status >= 500 ? { kind: "unavailable", message: "The server had a problem. Try again in a moment." } : { kind: "other", message: error.message.trim() || "That could not be done." };
  }
}

/** Who deleted the chat, for a row of the log: the name, or the address when there is no name. */
export const deletedByText = (entry: Pick<ReviewEntry, "reviewer_name" | "reviewer_email" | "reviewer_id">): string => `Deleted by ${reviewerText(entry)}`;

export const DELETE_CONFIRM_TEXT = "This permanently deletes the conversation for its owner. The deletion is logged and the owner can see that it happened.";

export const CONFIRM_TEXT = "Opening this chat will be logged with your name. Continue?";
