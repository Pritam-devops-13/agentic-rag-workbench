import { describe, expect, it } from "vitest";

import { ApiError } from "@/lib/api";
import { formatDate, formatDateTime } from "@/lib/format";

import {
  INVITED_TEXT,
  agentRequestHref,
  awaitsAgentWork,
  doneText,
  buildRequest,
  decidePath,
  decisionText,
  describeRequestError,
  draftProblems,
  emptyDraft,
  isEmailLike,
  listPath,
  manageable,
  memberLabel,
  noteBody,
  outcomeText,
  pendingOf,
  removablePeople,
  requesterText,
  approvedMessage,
  subjectText,
  submitPath,
  type AccessRequest,
  type RequestDraft
} from "./access-requests";

const request = (extra: Partial<AccessRequest> = {}): AccessRequest => ({
  id: "r1", kind: "add_member", status: "pending", project_id: "p1", project_name: "Finance", requester_id: "u1", requester_name: "Ada Lovelace", requester_email: "ada@example.com",
  subject_email: "bob@example.com", subject_user_id: null, subject_name: "Bob Roy", agent_name: null, agent_purpose: null, reason: "He joins the team",
  created_at: "2026-11-02T09:00:00Z", decided_by: null, decided_by_name: null, decided_at: null, decision_note: null, outcome: null, waiting_for_sign_in: false, ...extra
});
const draft = (extra: Partial<RequestDraft> = {}): RequestDraft => ({ ...emptyDraft("add_member", "p1"), reason: "He joins the team", subjectEmail: "bob@example.com", ...extra });

describe("outcomeText", () => {
  it("says what came of an approved request", () => {
    expect(outcomeText(request({ status: "approved", outcome: "granted" }))).toBe("Added to the workspace");
    expect(outcomeText(request({ status: "approved", outcome: "removed", kind: "remove_member" }))).toBe("Removed from the workspace");
    expect(outcomeText(request({ status: "approved", outcome: "agent_to_build", kind: "create_agent" }))).toBe("Approved: an administrator will build the agent");
    expect(outcomeText(request({ status: "approved", outcome: "agent_to_delete", kind: "delete_agent" }))).toBe("Approved: an administrator will delete the agent");
  });
  it("says an invited person gets access when they first sign in", () => {
    expect(outcomeText(request({ status: "approved", outcome: "invited", waiting_for_sign_in: true }))).toBe(INVITED_TEXT);
    expect(outcomeText(request({ status: "approved", outcome: "granted", waiting_for_sign_in: true }))).toBe(INVITED_TEXT);
  });
  it("has nothing to say for a request that is not approved", () => {
    expect(outcomeText(request())).toBeNull();
    expect(outcomeText(request({ status: "rejected", outcome: "granted" }))).toBeNull();
  });
});

describe("approvedMessage", () => {
  it("tells an administrator the outcome", () => {
    expect(approvedMessage(request({ outcome: "invited", waiting_for_sign_in: true }))).toBe("Approved. Invitation sent.");
    expect(approvedMessage(request({ outcome: "granted" }))).toMatch(/added to the workspace/);
    expect(approvedMessage(request({ outcome: "removed" }))).toMatch(/removed from the workspace/);
    expect(approvedMessage(request({ outcome: "agent_to_build" }))).toMatch(/build the agent/);
    expect(approvedMessage(request({ outcome: null }))).toBe("Approved.");
  });
});

describe("subjects and decisions", () => {
  it("names the person or the agent", () => {
    expect(subjectText(request())).toBe("Bob Roy (bob@example.com)");
    expect(subjectText(request({ subject_name: null }))).toBe("bob@example.com");
    expect(subjectText(request({ kind: "remove_member", subject_email: null, subject_name: null, subject_user_id: "u9" }))).toBe("u9");
    expect(subjectText(request({ kind: "create_agent", agent_name: "Triage" }))).toBe("Triage");
  });
  it("names the requester with what is known", () => {
    expect(requesterText(request())).toBe("Ada Lovelace (ada@example.com)");
    expect(requesterText(request({ requester_name: null, requester_email: null }))).toBe("u1");
  });
  it("says who decided and when, only once decided", () => {
    expect(decisionText(request())).toBe("");
    const decided = request({ status: "approved", decided_by: "u2", decided_by_name: "Grace Hopper", decided_at: "2026-11-03T10:00:00Z" });
    expect(decisionText(decided)).toBe(`Approved by Grace Hopper on ${formatDateTime("2026-11-03T10:00:00Z")}`);
    expect(decisionText({ ...decided, status: "rejected", decided_by_name: null })).toBe(`Rejected by u2 on ${formatDateTime("2026-11-03T10:00:00Z")}`);
  });
  it("counts the pending ones", () => {
    expect(pendingOf([request(), request({ status: "approved" }), request({ status: "pending" })])).toBe(2);
  });
});

describe("what the form offers", () => {
  it("offers only the workspaces the caller manages", () => {
    const ws = [{ id: "a", can: { edit: true, manage: true } }, { id: "b", can: { edit: true, manage: false } }, { id: "c", can: null }, { id: "d" }];
    expect(manageable(ws).map((w) => w.id)).toEqual(["a"]);
  });
  it("offers only plain members for removal", () => {
    const members = [{ user_id: "1", name: "Ann", email: null, role: "owner" }, { user_id: "2", name: "Bob", email: "b@x.io", role: "member" }];
    expect(removablePeople(members).map((m) => m.user_id)).toEqual(["2"]);
    expect(memberLabel(members[1])).toBe("Bob (b@x.io)");
    expect(memberLabel({ user_id: "3", name: null, email: null })).toBe("3");
  });
});

describe("draftProblems", () => {
  it("accepts a complete draft of each kind", () => {
    expect(draftProblems(draft())).toEqual({});
    expect(draftProblems(draft({ kind: "remove_member", subjectUserId: "u2", subjectEmail: "" }))).toEqual({});
    expect(draftProblems(draft({ kind: "create_agent", agentName: "Triage", agentPurpose: "Sorts incoming tickets" }))).toEqual({});
    expect(draftProblems(draft({ kind: "delete_agent", agentName: "Triage" }))).toEqual({});
  });
  it("requires a workspace and a reason of at least 5 characters", () => {
    expect(draftProblems(draft({ projectId: "" })).projectId).toBeTruthy();
    expect(draftProblems(draft({ reason: "abcd" })).reason).toMatch(/at least 5/);
    expect(draftProblems(draft({ reason: "  abcd  " })).reason).toBeTruthy();
    expect(draftProblems(draft({ reason: "abcde" })).reason).toBeUndefined();
    expect(draftProblems(draft({ reason: "x".repeat(1001) })).reason).toMatch(/at most 1000/);
  });
  it("checks the fields of each kind", () => {
    expect(draftProblems(draft({ subjectEmail: "" })).subjectEmail).toBeTruthy();
    expect(draftProblems(draft({ subjectEmail: "nope" })).subjectEmail).toMatch(/valid email/);
    expect(draftProblems(draft({ kind: "remove_member", subjectUserId: "" })).subjectUserId).toBeTruthy();
    expect(draftProblems(draft({ kind: "create_agent", agentName: "", agentPurpose: "" }))).toMatchObject({ agentName: expect.any(String), agentPurpose: expect.any(String) });
    expect(draftProblems(draft({ kind: "create_agent", agentName: "A", agentPurpose: "Sorts incoming tickets" })).agentName).toMatch(/at least 2/);
    expect(draftProblems(draft({ kind: "create_agent", agentName: "x".repeat(81), agentPurpose: "Sorts incoming tickets" })).agentName).toMatch(/at most 80/);
    expect(draftProblems(draft({ kind: "create_agent", agentName: "Triage", agentPurpose: "too short" })).agentPurpose).toMatch(/at least 10/);
    expect(draftProblems(draft({ kind: "create_agent", agentName: "Triage", agentPurpose: "x".repeat(1001) })).agentPurpose).toMatch(/at most 1000/);
    expect(draftProblems(draft({ kind: "delete_agent", agentName: "" })).agentName).toBeTruthy();
  });
  it("does not ask for fields the kind does not use", () => {
    expect(draftProblems(draft({ kind: "delete_agent", agentName: "Triage", agentPurpose: "", subjectEmail: "" }))).toEqual({});
  });
  it("tells a plausible address from a bad one", () => {
    expect(isEmailLike(" a@b.co ")).toBe(true);
    for (const bad of ["", "a", "a@b", "a@@b.co", "@b.co", "a b@c.co", "a@b.co,c@d.co"]) expect(isEmailLike(bad)).toBe(false);
  });
});

describe("buildRequest", () => {
  it("sends only what the kind uses, trimmed", () => {
    expect(buildRequest(draft({ reason: "  He joins  ", subjectEmail: " bob@example.com ", subjectName: " Bob " }))).toEqual({ kind: "add_member", reason: "He joins", subject_email: "bob@example.com", subject_name: "Bob" });
    expect(buildRequest(draft({ subjectName: "  " }))).toEqual({ kind: "add_member", reason: "He joins the team", subject_email: "bob@example.com" });
    expect(buildRequest(draft({ kind: "remove_member", subjectUserId: "u2", agentName: "stray" }))).toEqual({ kind: "remove_member", reason: "He joins the team", subject_user_id: "u2" });
    expect(buildRequest(draft({ kind: "create_agent", agentName: " Triage ", agentPurpose: " Sorts incoming tickets " }))).toEqual({ kind: "create_agent", reason: "He joins the team", agent_name: "Triage", agent_purpose: "Sorts incoming tickets" });
    expect(buildRequest(draft({ kind: "delete_agent", agentName: "Triage", agentPurpose: "ignored" }))).toEqual({ kind: "delete_agent", reason: "He joins the team", agent_name: "Triage" });
  });
});

describe("paths and notes", () => {
  it("builds the calls", () => {
    expect(submitPath("p 1")).toBe("/projects/p%201/access-requests");
    expect(listPath("pending")).toBe("/access-requests?status=pending");
    expect(listPath("all")).toBe("/access-requests");
    expect(decidePath("r1", "approve")).toBe("/access-requests/r1/approve");
  });
  it("sends a note only when there is one, within the limit", () => {
    expect(noteBody("   ")).toBeNull();
    expect(noteBody(" fine ")).toEqual({ note: "fine" });
    expect(noteBody("x".repeat(600))?.note).toHaveLength(500);
  });
});

describe("describeRequestError", () => {
  const err = (status: number, message = "server words") => new ApiError(message, status);
  it("explains each status", () => {
    expect(describeRequestError(err(403), "submit")).toMatchObject({ kind: "forbidden", message: expect.stringMatching(/owner/) });
    expect(describeRequestError(err(403), "decide")).toMatchObject({ kind: "forbidden", message: expect.stringMatching(/administrator/) });
    expect(describeRequestError(err(404), "submit").kind).toBe("not_found");
    expect(describeRequestError(err(409, "There is already an open request."), "submit")).toEqual({ kind: "conflict", message: "There is already an open request." });
    expect(describeRequestError(err(409), "decide").message).toMatch(/already been decided/);
    expect(describeRequestError(err(422, "reason: too short"), "submit")).toEqual({ kind: "invalid", message: "reason: too short" });
    expect(describeRequestError(err(503), "decide").kind).toBe("unavailable");
    expect(describeRequestError(err(500, "secret internals"), "mine").message).not.toMatch(/secret/);
    expect(describeRequestError(new Error("x"), "mine").kind).toBe("other");
  });
});

describe("agent requests that were carried out", () => {
  const approvedAgent = (extra: Partial<Parameters<typeof outcomeText>[0]>) => ({ status: "approved" as const, kind: "create_agent" as const, outcome: "agent_to_build" as const, waiting_for_sign_in: false, ...extra });

  it("words the wait and then what was done", () => {
    expect(outcomeText(approvedAgent({}))).toBe("Approved: an administrator will build the agent");
    expect(outcomeText(approvedAgent({ fulfilled_agent: null }))).toBe("Approved: an administrator will build the agent");
    expect(outcomeText(approvedAgent({ fulfilled_agent: "helper" }))).toBe("Built: helper");
    expect(outcomeText(approvedAgent({ kind: "delete_agent", outcome: "agent_to_delete" }))).toBe("Approved: an administrator will delete the agent");
    expect(outcomeText(approvedAgent({ kind: "delete_agent", outcome: "agent_to_delete", fulfilled_agent: "old-bot" }))).toBe("Deleted: old-bot");
  });

  it("says Done with the agent and the date, only once it is done", () => {
    expect(doneText({ fulfilled_agent: null, fulfilled_at: null })).toBeNull();
    expect(doneText({ fulfilled_agent: "helper", fulfilled_at: "2026-11-04T09:00:00Z" })).toBe(`Done: helper (${formatDate("2026-11-04T09:00:00Z")})`);
    expect(doneText({ fulfilled_agent: "helper", fulfilled_at: null })).toBe("Done: helper");
  });

  it("knows when an administrator still has work to do", () => {
    expect(awaitsAgentWork({ status: "approved", kind: "create_agent", fulfilled_agent: null })).toBe(true);
    expect(awaitsAgentWork({ status: "approved", kind: "delete_agent" })).toBe(true);
    expect(awaitsAgentWork({ status: "approved", kind: "delete_agent", fulfilled_agent: "x" })).toBe(false);
    expect(awaitsAgentWork({ status: "pending", kind: "create_agent", fulfilled_agent: null })).toBe(false);
    expect(awaitsAgentWork({ status: "approved", kind: "add_member", fulfilled_agent: null })).toBe(false);
  });

  it("links to the agents screen with what the request asked", () => {
    const create = new URL(agentRequestHref({ id: "req_1", kind: "create_agent", agent_name: "Ticket Triage", agent_purpose: "Sorts tickets & more", project_id: "p 1" }), "http://x");
    expect(create.pathname).toBe("/app/agents/library");
    expect(Object.fromEntries(create.searchParams)).toEqual({ request: "req_1", name: "Ticket Triage", purpose: "Sorts tickets & more", project: "p 1" });
    const remove = new URL(agentRequestHref({ id: "req_2", kind: "delete_agent", agent_name: "old-bot", agent_purpose: null, project_id: "p1" }), "http://x");
    expect(Object.fromEntries(remove.searchParams)).toEqual({ request: "req_2", delete: "old-bot", project: "p1" });
  });

  it("asks to choose an agent, not to type one, when deleting", () => {
    expect(draftProblems({ ...emptyDraft("delete_agent", "p1"), reason: "Retired for good" }).agentName).toBe("Choose the agent to delete.");
    expect(draftProblems({ ...emptyDraft("create_agent", "p1"), reason: "Retired for good" }).agentName).toBe("Enter the agent's name.");
  });
});
