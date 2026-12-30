import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { WorkspaceUserProvider } from "@/hooks/use-workspace-user";
import type { AccessRequest, RequestStatus } from "@/lib/access-requests";
import { ApiError } from "@/lib/api";
import { formatDate } from "@/lib/format";
import type { User } from "@/lib/types";

import ApprovalsPage from "./approvals-page";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const entry = (extra: Partial<AccessRequest> = {}): AccessRequest => ({
  id: "r1", kind: "add_member", status: "pending", project_id: "p1", project_name: "Finance", requester_id: "u1", requester_name: "Ada Lovelace", requester_email: "ada@example.com",
  subject_email: "bob@example.com", subject_user_id: null, subject_name: "Bob Roy", agent_name: null, agent_purpose: null, reason: "He joins the team",
  created_at: "2026-11-02T09:00:00Z", decided_by: null, decided_by_name: null, decided_at: null, decision_note: null, outcome: null, waiting_for_sign_in: false, ...extra
});

let all: AccessRequest[];
let onDecide: (id: string, action: string, body: { note?: string }) => AccessRequest;

const calls = () => apiRequest.mock.calls.map(([path, init]) => `${(init as RequestInit | undefined)?.method ?? "GET"} ${String(path)}`);

beforeEach(() => {
  apiRequest.mockReset();
  all = [
    entry({ id: "r1" }),
    entry({ id: "r2", kind: "create_agent", agent_name: "Triage", agent_purpose: "Sorts incoming tickets", subject_email: null, subject_name: null, requester_name: null, requester_email: "cara@example.com", reason: "Too many tickets" }),
    entry({ id: "r3", status: "approved", outcome: "granted", decided_by_name: "Grace Hopper", decided_at: "2026-11-03T10:00:00Z", decision_note: "Welcome" }),
    entry({ id: "r4", status: "rejected", kind: "delete_agent", agent_name: "Old bot", decided_by_name: "Grace Hopper", decided_at: "2026-11-03T11:00:00Z" })
  ];
  onDecide = (id, action, body) => {
    const found = all.find((item) => item.id === id)!;
    const decided: AccessRequest = { ...found, status: action === "approve" ? "approved" : "rejected", outcome: action === "approve" ? (found.kind === "add_member" ? "invited" : "agent_to_build") : null, waiting_for_sign_in: found.kind === "add_member", decided_by_name: "Grace Hopper", decided_at: "2026-11-03T12:00:00Z", decision_note: body.note ?? null };
    all = all.map((item) => (item.id === id ? decided : item));
    return decided;
  };
  apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
    const url = new URL(path, "http://x");
    const parts = url.pathname.split("/").filter(Boolean);
    if (init?.method === "POST") return onDecide(parts[1], parts[2], init.body ? JSON.parse(String(init.body)) : {});
    if (url.pathname === "/access-requests") {
      const status = url.searchParams.get("status") as RequestStatus | null;
      return all.filter((item) => !status || item.status === status);
    }
    throw new Error(`unexpected ${path}`);
  });
});
afterEach(cleanup);

const admin: User = { workos_id: "u9", tenant_id: "org_1", role: "admin", features: { access_admin: true } };
const member: User = { workos_id: "u1", tenant_id: "org_1", role: "member", features: { access_admin: false } };
const show = async (as: User = admin) => {
  render(<WorkspaceUserProvider user={as}><ApprovalsPage /></WorkspaceUserProvider>);
  if (as.features?.access_admin === true) await waitFor(() => expect(screen.queryByRole("status", { name: "Loading requests" })).toBeNull());
};
const card = (name: RegExp | string) => screen.getByRole("article", { name });

describe("ApprovalsPage: who may see it", () => {
  it("says it is for administrators, and asks the server for nothing, when the caller may not decide", async () => {
    await show(member);
    expect(screen.getByRole("alert")).toHaveTextContent(/Only administrators/);
    expect(screen.queryByRole("button", { name: "Pending" })).toBeNull();
    expect(apiRequest).not.toHaveBeenCalled();
  });

  it("is closed to someone with no feature list at all", async () => {
    await show({ workos_id: "u", tenant_id: "o", role: "admin" });
    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(apiRequest).not.toHaveBeenCalled();
  });
});

describe("ApprovalsPage: the list", () => {
  it("shows pending requests first, with who asked, where, what, about whom and why", async () => {
    await show();
    expect(screen.getByRole("heading", { name: "Approvals", level: 1 })).toBeInTheDocument();
    expect(calls()).toEqual(["GET /access-requests?status=pending"]);
    expect(screen.getByRole("button", { name: "Pending" })).toHaveAttribute("aria-pressed", "true");
    const add = card(/Add a person/);
    expect(within(add).getByText("Ada Lovelace (ada@example.com)")).toBeInTheDocument();
    expect(within(add).getByText("Finance")).toBeInTheDocument();
    expect(within(add).getByText("Bob Roy (bob@example.com)")).toBeInTheDocument();
    expect(within(add).getByText("He joins the team")).toBeInTheDocument();
    expect(within(add).getByText("Pending")).toBeInTheDocument();
    const agent = card(/Create an agent/);
    expect(within(agent).getByText("cara@example.com")).toBeInTheDocument();
    expect(within(agent).getByText("Sorts incoming tickets")).toBeInTheDocument();
    expect(screen.getAllByRole("article")).toHaveLength(2);
  });

  it("asks for the other statuses, and for none at all for All", async () => {
    await show();
    fireEvent.click(screen.getByRole("button", { name: "Approved" }));
    await screen.findByText("Added to the workspace");
    expect(screen.getByRole("button", { name: "Approved" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByRole("button", { name: /^Approve / })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Rejected" }));
    await screen.findByRole("article", { name: /Delete an agent/ });
    fireEvent.click(screen.getByRole("button", { name: "All" }));
    await waitFor(() => expect(screen.getAllByRole("article")).toHaveLength(4));
    expect(calls()).toEqual(["GET /access-requests?status=pending", "GET /access-requests?status=approved", "GET /access-requests?status=rejected", "GET /access-requests"]);
  });

  it("gives decided requests no buttons, and says who decided, when and what they noted", async () => {
    await show();
    fireEvent.click(screen.getByRole("button", { name: "All" }));
    await waitFor(() => expect(screen.getAllByRole("article")).toHaveLength(4));
    const approved = screen.getAllByRole("article")[2];
    expect(within(approved).queryByRole("button")).toBeNull();
    expect(within(approved).getByText(/Approved by Grace Hopper/)).toBeInTheDocument();
    expect(within(approved).getByText("Note: Welcome")).toBeInTheDocument();
    expect(within(screen.getAllByRole("article")[3]).getByText(/Rejected by Grace Hopper/)).toBeInTheDocument();
  });

  it("says when nothing is waiting", async () => {
    all = [];
    await show();
    expect(screen.getByText("Nothing is waiting for you")).toBeInTheDocument();
  });

  it("says when the list could not be loaded", async () => {
    apiRequest.mockImplementation(async () => { throw new ApiError("Forbidden", 403); });
    await show();
    expect(screen.getByRole("alert")).toHaveTextContent("Only an administrator may do that.");
  });
});

describe("ApprovalsPage: deciding", () => {
  it("names each button after its request, so they can be told apart", async () => {
    await show();
    expect(screen.getByRole("button", { name: /Approve Add a person: Bob Roy/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Reject Create an agent: Triage/ })).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: /Note for Add a person/ })).toBeInTheDocument();
  });

  it("approves with a note, says an invitation was sent, and refreshes the list", async () => {
    await show();
    fireEvent.change(screen.getByRole("textbox", { name: /Note for Add a person/ }), { target: { value: " Welcome " } });
    fireEvent.click(screen.getByRole("button", { name: /Approve Add a person/ }));
    expect(await screen.findByText(/Approved\. Invitation sent\./)).toBeInTheDocument();
    expect(calls()).toContain("POST /access-requests/r1/approve");
    expect(apiRequest).toHaveBeenCalledWith("/access-requests/r1/approve", { method: "POST", body: JSON.stringify({ note: "Welcome" }) });
    await waitFor(() => expect(screen.getAllByRole("article")).toHaveLength(1));
    expect(calls().filter((call) => call.startsWith("GET"))).toHaveLength(2);
  });

  it("approves without a note by sending no body", async () => {
    await show();
    fireEvent.click(screen.getByRole("button", { name: /Approve Create an agent/ }));
    expect(await screen.findByText(/Approved\. An administrator still has to build the agent\./)).toBeInTheDocument();
    expect(apiRequest).toHaveBeenCalledWith("/access-requests/r2/approve", { method: "POST" });
  });

  it("rejects with a note and says so", async () => {
    await show();
    fireEvent.change(screen.getByRole("textbox", { name: /Note for Create an agent/ }), { target: { value: "Use the shared one" } });
    fireEvent.click(screen.getByRole("button", { name: /Reject Create an agent/ }));
    expect(await screen.findByText(/^Rejected\./)).toBeInTheDocument();
    expect(apiRequest).toHaveBeenCalledWith("/access-requests/r2/reject", { method: "POST", body: JSON.stringify({ note: "Use the shared one" }) });
    await waitFor(() => expect(screen.getAllByRole("article")).toHaveLength(1));
  });

  it("disables every button while a decision is in flight", async () => {
    let finish: () => void = () => undefined;
    const original = apiRequest.getMockImplementation()!;
    apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
      if (init?.method === "POST") await new Promise<void>((resolve) => { finish = resolve; });
      return original(path, init);
    });
    await show();
    fireEvent.click(screen.getByRole("button", { name: /Approve Add a person/ }));
    await waitFor(() => expect(screen.getByRole("button", { name: /Reject Create an agent/ })).toBeDisabled());
    for (const button of screen.getAllByRole("button", { name: /^(Approve|Reject) / })) expect(button).toBeDisabled();
    expect(screen.getByRole("textbox", { name: /Note for Add a person/ })).toBeDisabled();
    finish();
    await screen.findByText(/Invitation sent/);
    await waitFor(() => expect(screen.getByRole("button", { name: /Reject Create an agent/ })).toBeEnabled());
  });

  it("says a request was already decided (409) and refreshes the list", async () => {
    onDecide = (id) => {
      all = all.map((item) => (item.id === id ? { ...item, status: "approved" as const } : item));
      throw new ApiError("Request already decided.", 409);
    };
    await show();
    fireEvent.click(screen.getByRole("button", { name: /Approve Add a person/ }));
    expect(await screen.findByText(/already been decided\. The list has been refreshed/)).toBeInTheDocument();
    await waitFor(() => expect(screen.getAllByRole("article")).toHaveLength(1));
    expect(calls().filter((call) => call.startsWith("GET"))).toHaveLength(2);
  });

  it("asks to try again on a 503", async () => {
    onDecide = () => { throw new ApiError("busy", 503); };
    await show();
    fireEvent.click(screen.getByRole("button", { name: /Reject Add a person/ }));
    expect(await screen.findByText(/temporarily unavailable\. Try again/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Reject Add a person/ })).toBeEnabled();
  });
});

describe("ApprovalsPage: carrying out an approved agent request", () => {
  const approved = { status: "approved" as const, decided_by_name: "Grace Hopper", decided_at: "2026-11-03T10:00:00Z" };
  const agentNeeds = (extra: Partial<AccessRequest>) => entry({ project_id: "p1", requester_name: null, subject_email: null, subject_name: null, ...approved, ...extra });

  async function showAll() {
    await show();
    fireEvent.click(screen.getByRole("button", { name: "All" }));
    await waitFor(() => expect(screen.getAllByRole("article")).toHaveLength(all.length));
  }

  it("links an approved create request that is not built yet to the agents screen with what was asked", async () => {
    all = [agentNeeds({ id: "req_build1", kind: "create_agent", agent_name: "Ticket Triage", agent_purpose: "Sorts incoming tickets", outcome: "agent_to_build" })];
    await showAll();
    const link = screen.getByRole("link", { name: /Build the agent Ticket Triage/ });
    expect(link).toHaveTextContent("Build this agent");
    const url = new URL(link.getAttribute("href")!, "http://x");
    expect(url.pathname).toBe("/app/agents/library");
    expect(Object.fromEntries(url.searchParams)).toEqual({ request: "req_build1", name: "Ticket Triage", purpose: "Sorts incoming tickets", project: "p1" });
    expect(within(card(/Create an agent/)).getByText("Approved: an administrator will build the agent")).toBeInTheDocument();
  });

  it("links an approved delete request that is not carried out yet to the agents screen with the agent to delete", async () => {
    all = [agentNeeds({ id: "req_del1", kind: "delete_agent", agent_name: "old-bot", outcome: "agent_to_delete" })];
    await showAll();
    const link = screen.getByRole("link", { name: /Delete the agent old-bot/ });
    expect(link).toHaveTextContent("Delete this agent");
    const url = new URL(link.getAttribute("href")!, "http://x");
    expect(Object.fromEntries(url.searchParams)).toEqual({ request: "req_del1", delete: "old-bot", project: "p1" });
  });

  it("says what was done, and when, instead of offering the link, once the agent was built or deleted", async () => {
    all = [
      agentNeeds({ id: "a", kind: "create_agent", agent_name: "Helper", agent_purpose: "Helps people today", outcome: "agent_to_build", fulfilled_agent: "helper", fulfilled_at: "2026-11-04T09:00:00Z" }),
      agentNeeds({ id: "b", kind: "delete_agent", agent_name: "old-bot", outcome: "agent_to_delete", fulfilled_agent: "old-bot", fulfilled_at: "2026-11-05T09:00:00Z" })
    ];
    await showAll();
    expect(screen.queryByRole("link")).toBeNull();
    const [built, deleted] = screen.getAllByRole("article");
    expect(within(built).getByText(`Done: helper (${formatDate("2026-11-04T09:00:00Z")})`)).toBeInTheDocument();
    expect(within(deleted).getByText(`Done: old-bot (${formatDate("2026-11-05T09:00:00Z")})`)).toBeInTheDocument();
  });

  it("offers no link for a pending, rejected or other kind of request", async () => {
    all = [
      entry({ id: "a", kind: "create_agent", agent_name: "Triage", agent_purpose: "Sorts incoming tickets" }),
      entry({ id: "b", status: "rejected", kind: "delete_agent", agent_name: "old-bot" }),
      agentNeeds({ id: "c", kind: "add_member", outcome: "granted" })
    ];
    await showAll();
    expect(screen.queryByRole("link")).toBeNull();
  });
});
