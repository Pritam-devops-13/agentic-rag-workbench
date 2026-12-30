import { ApiError } from "@/lib/api";
import { formatDate, formatDateTime } from "@/lib/format";

/** Access requests: a workspace owner asks an administrator to add or remove a person, or to build or delete an agent.
 *  Pure helpers: the labels, the checks that mirror the server's, and the shapes of the calls. The server has the last word. */

export const REASON_MIN = 5;
export const REASON_MAX = 1000;
export const AGENT_NAME_MIN = 2;
export const AGENT_NAME_MAX = 80;
export const PURPOSE_MIN = 10;
export const PURPOSE_MAX = 1000;
export const NOTE_MAX = 500;

export type RequestKind = "add_member" | "remove_member" | "create_agent" | "delete_agent";
export type RequestStatus = "pending" | "approved" | "rejected";
export type RequestOutcome = "granted" | "invited" | "removed" | "agent_to_build" | "agent_to_delete";

export type AccessRequest = {
  id: string;
  kind: RequestKind;
  status: RequestStatus;
  project_id: string;
  project_name: string | null;
  requester_id: string;
  requester_name: string | null;
  requester_email: string | null;
  subject_email: string | null;
  subject_user_id: string | null;
  subject_name: string | null;
  agent_name: string | null;
  agent_purpose: string | null;
  reason: string;
  created_at: string;
  decided_by: string | null;
  decided_by_name: string | null;
  decided_at: string | null;
  decision_note: string | null;
  outcome: RequestOutcome | null;
  waiting_for_sign_in: boolean;
  /** The agent an administrator built or deleted for an approved create_agent or delete_agent request, once they did. */
  fulfilled_agent?: string | null;
  fulfilled_at?: string | null;
};

/** A person of a workspace, as `GET /projects/{id}/members` lists them. */
export type WorkspaceMember = { user_id: string; name: string | null; email: string | null; role: string };

export const KINDS: RequestKind[] = ["add_member", "remove_member", "create_agent", "delete_agent"];
export const KIND_LABELS: Record<RequestKind, string> = {
  add_member: "Add a person",
  remove_member: "Remove a person",
  create_agent: "Create an agent",
  delete_agent: "Delete an agent"
};
export const STATUS_LABELS: Record<RequestStatus, string> = { pending: "Pending", approved: "Approved", rejected: "Rejected" };

/** What the approvals screen can be asked to show. "all" asks for no status. */
export type StatusFilter = RequestStatus | "all";
export const FILTERS: Array<{ value: StatusFilter; label: string }> = [
  { value: "pending", label: "Pending" },
  { value: "approved", label: "Approved" },
  { value: "rejected", label: "Rejected" },
  { value: "all", label: "All" }
];

export const INVITED_TEXT = "Invited; access is applied when they first sign in";

const OUTCOME_TEXT: Record<RequestOutcome, string> = {
  granted: "Added to the workspace",
  invited: INVITED_TEXT,
  removed: "Removed from the workspace",
  agent_to_build: "Approved: an administrator will build the agent",
  agent_to_delete: "Approved: an administrator will delete the agent"
};

const isAgentKind = (kind: RequestKind) => kind === "create_agent" || kind === "delete_agent";

/** Whether an approved agent request has been carried out: the agent was built or deleted, and the server says which. */
export const isFulfilled = (request: Pick<AccessRequest, "fulfilled_agent">): boolean => Boolean(request.fulfilled_agent?.trim());

/** What came of an approved request, in words; null for one that is not approved or has no outcome to report. An agent
 *  request reads "Approved: an administrator will build the agent" until it is carried out, then "Built: x" or "Deleted: x". */
export function outcomeText(request: Pick<AccessRequest, "status" | "kind" | "outcome" | "waiting_for_sign_in"> & Partial<Pick<AccessRequest, "fulfilled_agent">>): string | null {
  if (request.status !== "approved") return null;
  if (request.kind === "add_member" && request.waiting_for_sign_in) return INVITED_TEXT;
  if (isAgentKind(request.kind) && request.fulfilled_agent?.trim()) return `${request.kind === "create_agent" ? "Built" : "Deleted"}: ${request.fulfilled_agent.trim()}`;
  return request.outcome ? OUTCOME_TEXT[request.outcome] : null;
}

/** What the screen tells an administrator right after they approved: the outcome, as an event. */
export function approvedMessage(request: Pick<AccessRequest, "kind" | "outcome" | "waiting_for_sign_in">): string {
  if (request.outcome === "invited" || (request.kind === "add_member" && request.waiting_for_sign_in)) return "Approved. Invitation sent.";
  switch (request.outcome) {
    case "granted": return "Approved. The person was added to the workspace.";
    case "removed": return "Approved. The person was removed from the workspace.";
    case "agent_to_build": return "Approved. An administrator still has to build the agent.";
    case "agent_to_delete": return "Approved. An administrator still has to delete the agent.";
    default: return "Approved.";
  }
}

export const rejectedMessage = "Rejected. The requester will see your note, if you left one.";

/** Who or what the request is about: the person (name and address) or the agent. */
export function subjectText(request: Pick<AccessRequest, "kind" | "subject_name" | "subject_email" | "subject_user_id" | "agent_name">): string {
  if (request.kind === "create_agent" || request.kind === "delete_agent") return request.agent_name?.trim() || "An agent";
  const name = request.subject_name?.trim();
  const email = request.subject_email?.trim();
  if (name && email) return `${name} (${email})`;
  return name || email || request.subject_user_id || "A person";
}

export const requesterText = (request: Pick<AccessRequest, "requester_name" | "requester_email" | "requester_id">): string => {
  const name = request.requester_name?.trim();
  const email = request.requester_email?.trim();
  if (name && email) return `${name} (${email})`;
  return name || email || request.requester_id;
};

export const workspaceText = (request: Pick<AccessRequest, "project_name" | "project_id">): string => request.project_name?.trim() || request.project_id;

/** "Approved by Ada Lovelace on 28 Oct 2026, 14:05" (or "Rejected by ..."); empty while pending. */
export function decisionText(request: Pick<AccessRequest, "status" | "decided_by" | "decided_by_name" | "decided_at">): string {
  if (request.status === "pending") return "";
  const who = request.decided_by_name?.trim() || request.decided_by;
  const when = formatDateTime(request.decided_at);
  return [`${STATUS_LABELS[request.status]}${who ? ` by ${who}` : ""}`, when ? `on ${when}` : ""].filter(Boolean).join(" ");
}

/** "Done: Triage (3 Nov 2026)" for an agent request that was carried out; null while it is not. */
export function doneText(request: Pick<AccessRequest, "fulfilled_agent" | "fulfilled_at">): string | null {
  const agent = request.fulfilled_agent?.trim();
  if (!agent) return null;
  const when = formatDate(request.fulfilled_at);
  return `Done: ${agent}${when ? ` (${when})` : ""}`;
}

/** Whether an administrator still has something to do for the request: it is an approved agent request not yet carried out. */
export const awaitsAgentWork = (request: Pick<AccessRequest, "status" | "kind" | "fulfilled_agent">): boolean =>
  request.status === "approved" && isAgentKind(request.kind) && !isFulfilled(request);

/** The agents screen. */
export const AGENTS_SCREEN = "/app/agents/library";

/** Where an administrator carries out an approved agent request: the agents screen, told which request it is for and what
 *  was asked (the name, the purpose and the workspace to build; the agent to delete). */
export function agentRequestHref(request: Pick<AccessRequest, "id" | "kind" | "agent_name" | "agent_purpose" | "project_id">): string {
  const params = new URLSearchParams({ request: request.id });
  if (request.kind === "create_agent") {
    if (request.agent_name) params.set("name", request.agent_name);
    if (request.agent_purpose) params.set("purpose", request.agent_purpose);
  } else if (request.agent_name) {
    params.set("delete", request.agent_name);
  }
  if (request.project_id) params.set("project", request.project_id);
  return `${AGENTS_SCREEN}?${params.toString()}`;
}

export const pendingOf = (requests: AccessRequest[]): number => requests.filter((request) => request.status === "pending").length;

// ── the workspaces and people the form offers ────────────────────────────────

/** Only the workspaces the caller owns: the only ones the server lets them ask about. */
export function manageable<T extends { can?: { manage: boolean } | null }>(workspaces: T[]): T[] {
  return workspaces.filter((workspace) => workspace.can?.manage === true);
}

/** Only people who hold a role of their own and are not owners: the ones a request can remove. */
export function removablePeople(members: WorkspaceMember[]): WorkspaceMember[] {
  return members.filter((member) => member.role === "member");
}

export const memberLabel = (member: Pick<WorkspaceMember, "name" | "email" | "user_id">): string => {
  const name = member.name?.trim();
  const email = member.email?.trim();
  if (name && email) return `${name} (${email})`;
  return name || email || member.user_id;
};

// ── the form ─────────────────────────────────────────────────────────────────

export type RequestDraft = {
  kind: RequestKind;
  projectId: string;
  reason: string;
  subjectEmail: string;
  subjectName: string;
  subjectUserId: string;
  agentName: string;
  agentPurpose: string;
};

export const emptyDraft = (kind: RequestKind = "add_member", projectId = ""): RequestDraft => ({ kind, projectId, reason: "", subjectEmail: "", subjectName: "", subjectUserId: "", agentName: "", agentPurpose: "" });

export type DraftField = "projectId" | "reason" | "subjectEmail" | "subjectName" | "subjectUserId" | "agentName" | "agentPurpose";
export type DraftProblems = Partial<Record<DraftField, string>>;

/** The server's rule for an address: not empty, one "@", a dot after it, no spaces. */
export function isEmailLike(value: string): boolean {
  const email = value.trim();
  if (!email || /[\s,;]/.test(email)) return false;
  const parts = email.split("@");
  return parts.length === 2 && parts[0] !== "" && parts[1].includes(".") && !parts[1].startsWith(".") && !parts[1].endsWith(".");
}

/** What is wrong with the draft, per field, mirroring the server's limits. An empty object means it can be sent. */
export function draftProblems(draft: RequestDraft): DraftProblems {
  const problems: DraftProblems = {};
  if (!draft.projectId) problems.projectId = "Choose a workspace.";
  const reason = draft.reason.trim();
  if (reason.length < REASON_MIN) problems.reason = `Give a reason of at least ${REASON_MIN} characters.`;
  else if (reason.length > REASON_MAX) problems.reason = `A reason is at most ${REASON_MAX} characters.`;

  if (draft.kind === "add_member") {
    if (!draft.subjectEmail.trim()) problems.subjectEmail = "Enter the person's email address.";
    else if (!isEmailLike(draft.subjectEmail)) problems.subjectEmail = "Enter a valid email address.";
  }
  if (draft.kind === "remove_member" && !draft.subjectUserId) problems.subjectUserId = "Choose the person to remove.";
  if (isAgentKind(draft.kind)) {
    const name = draft.agentName.trim();
    if (!name) problems.agentName = draft.kind === "delete_agent" ? "Choose the agent to delete." : "Enter the agent's name.";
    else if (name.length < AGENT_NAME_MIN) problems.agentName = `An agent name is at least ${AGENT_NAME_MIN} characters.`;
    else if (name.length > AGENT_NAME_MAX) problems.agentName = `An agent name is at most ${AGENT_NAME_MAX} characters.`;
  }
  if (draft.kind === "create_agent") {
    const purpose = draft.agentPurpose.trim();
    if (!purpose) problems.agentPurpose = "Say what the agent is for.";
    else if (purpose.length < PURPOSE_MIN) problems.agentPurpose = `Describe the purpose in at least ${PURPOSE_MIN} characters.`;
    else if (purpose.length > PURPOSE_MAX) problems.agentPurpose = `A purpose is at most ${PURPOSE_MAX} characters.`;
  }
  return problems;
}

export type RequestBody = {
  kind: RequestKind;
  reason: string;
  subject_email?: string;
  subject_name?: string;
  subject_user_id?: string;
  agent_name?: string;
  agent_purpose?: string;
};

/** The JSON body for the kind of request, with only the fields that kind uses, all trimmed. */
export function buildRequest(draft: RequestDraft): RequestBody {
  const body: RequestBody = { kind: draft.kind, reason: draft.reason.trim() };
  if (draft.kind === "add_member") {
    body.subject_email = draft.subjectEmail.trim();
    if (draft.subjectName.trim()) body.subject_name = draft.subjectName.trim();
  }
  if (draft.kind === "remove_member") body.subject_user_id = draft.subjectUserId;
  if (isAgentKind(draft.kind)) body.agent_name = draft.agentName.trim();
  if (draft.kind === "create_agent") body.agent_purpose = draft.agentPurpose.trim();
  return body;
}

export const submitPath = (projectId: string): string => `/projects/${encodeURIComponent(projectId)}/access-requests`;
export const membersPath = (projectId: string): string => `/projects/${encodeURIComponent(projectId)}/members`;
export const AGENTS_PATH = "/agents";
export const MINE_PATH = "/access-requests/mine";
export const listPath = (filter: StatusFilter): string => (filter === "all" ? "/access-requests" : `/access-requests?status=${filter}`);
export const decidePath = (id: string, action: "approve" | "reject"): string => `/access-requests/${encodeURIComponent(id)}/${action}`;

/** The note, trimmed, or null when there is nothing to send. */
export const noteBody = (note: string): { note: string } | null => (note.trim() ? { note: note.trim().slice(0, NOTE_MAX) } : null);

// ── errors ───────────────────────────────────────────────────────────────────

export type RequestAction = "submit" | "mine" | "list" | "decide" | "members" | "agents";
export type RequestFailureKind = "forbidden" | "not_found" | "conflict" | "invalid" | "unavailable" | "other";
export type RequestFailure = { kind: RequestFailureKind; message: string };

/** What to tell the person when a call failed. A 409 and a 422 carry the server's own explanation, which is shown. */
export function describeRequestError(error: unknown, action: RequestAction): RequestFailure {
  if (!(error instanceof ApiError)) return { kind: "other", message: "Could not reach the server. Check your connection and try again." };
  const detail = error.message.trim();
  switch (error.status) {
    case 403:
      return { kind: "forbidden", message: action === "submit" ? "Only an owner of this workspace may make this request." : action === "decide" || action === "list" ? "Only an administrator may do that." : "You do not have permission to do that." };
    case 404:
      return { kind: "not_found", message: action === "decide" ? "This request was not found. It may have been withdrawn." : "That workspace or request was not found." };
    case 409:
      return { kind: "conflict", message: action === "decide" ? "This request has already been decided." : detail || "There is already an open request for this, or the person is already in the workspace." };
    case 422:
      return { kind: "invalid", message: detail || "Some of what you entered is not valid." };
    case 429:
      return { kind: "unavailable", message: "Too many requests. Wait a moment and try again." };
    case 503:
      return { kind: "unavailable", message: "Requests are temporarily unavailable. Try again in a moment." };
    default:
      return error.status >= 500 ? { kind: "unavailable", message: "The server had a problem. Try again in a moment." } : { kind: "other", message: detail || "That could not be done." };
  }
}
