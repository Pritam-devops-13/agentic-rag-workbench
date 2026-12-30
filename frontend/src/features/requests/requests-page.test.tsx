import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { WorkspaceUserProvider } from "@/hooks/use-workspace-user";
import { INVITED_TEXT, REASON_MIN, decisionText, type AccessRequest, type WorkspaceMember } from "@/lib/access-requests";
import { ApiError } from "@/lib/api";
import type { Workspace } from "@/lib/channels";
import { formatDateTime } from "@/lib/format";

import RequestsPage from "./requests-page";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const workspace = (id: string, name: string, manage: boolean): Workspace => ({ id, name, description: "", collection_count: 1, can: { edit: true, manage } });
const entry = (extra: Partial<AccessRequest> = {}): AccessRequest => ({
  id: "r1", kind: "add_member", status: "pending", project_id: "p1", project_name: "Finance", requester_id: "u1", requester_name: "Ada Lovelace", requester_email: "ada@example.com",
  subject_email: "bob@example.com", subject_user_id: null, subject_name: "Bob Roy", agent_name: null, agent_purpose: null, reason: "He joins the team",
  created_at: "2026-11-02T09:00:00Z", decided_by: null, decided_by_name: null, decided_at: null, decision_note: null, outcome: null, waiting_for_sign_in: false, ...extra
});

let workspaces: Workspace[] | Error;
let mine: AccessRequest[] | Error;
let members: Record<string, WorkspaceMember[]>;
let agents: Array<{ name: string; project_id?: string | null }> | Error;
let onSubmit: (path: string, body: Record<string, unknown>) => AccessRequest;

const calls = () => apiRequest.mock.calls.map(([path, init]) => `${(init as RequestInit | undefined)?.method ?? "GET"} ${String(path)}`);
const posted = () => apiRequest.mock.calls.filter(([, init]) => (init as RequestInit | undefined)?.method === "POST").map(([path, init]) => [path, JSON.parse(String((init as RequestInit).body))]);

beforeEach(() => {
  apiRequest.mockReset();
  workspaces = [workspace("p1", "Finance", true), workspace("p2", "People", true), workspace("p3", "Legal", false)];
  mine = [];
  agents = [{ name: "billing-bot", project_id: "p1" }, { name: "triage", project_id: "p1" }, { name: "old-bot", project_id: "p2" }, { name: "everyone-bot", project_id: null }];
  members = { p1: [{ user_id: "u2", name: "Bob Roy", email: "bob@example.com", role: "member" }, { user_id: "u3", name: "Cara Owen", email: "cara@example.com", role: "owner" }], p2: [] };
  onSubmit = (path, body) => entry({ id: "new1", project_id: path.split("/")[2], ...(body as Partial<AccessRequest>) });
  apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
    const url = new URL(path, "http://x");
    const parts = url.pathname.split("/").filter(Boolean);
    if (url.pathname === "/projects") { if (workspaces instanceof Error) throw workspaces; return workspaces; }
    if (url.pathname === "/access-requests/mine") { if (mine instanceof Error) throw mine; return mine; }
    if (url.pathname === "/agents") { if (agents instanceof Error) throw agents; return agents; }
    if (parts[0] === "projects" && parts[2] === "members") return members[parts[1]] ?? [];
    if (parts[0] === "projects" && parts[2] === "access-requests" && init?.method === "POST") {
      const made = onSubmit(url.pathname, JSON.parse(String(init.body)));
      mine = [made, ...(mine as AccessRequest[])];
      return made;
    }
    throw new Error(`unexpected ${path}`);
  });
});
afterEach(cleanup);

const user = { workos_id: "u1", tenant_id: "org_1", role: "member", email: "ada@example.com" };
const show = async () => {
  render(<WorkspaceUserProvider user={user}><RequestsPage /></WorkspaceUserProvider>);
  await waitFor(() => expect(screen.queryByRole("status", { name: "Loading requests" })).toBeNull());
};
const form = () => screen.getByRole("form", { name: "New request" });
const choose = (label: string | RegExp, value: string) => fireEvent.change(within(form()).getByLabelText(label), { target: { value } });
const type = (label: string | RegExp, value: string) => fireEvent.change(within(form()).getByLabelText(label), { target: { value } });

describe("RequestsPage: the list", () => {
  it("says so when there are no requests", async () => {
    await show();
    expect(screen.getByRole("heading", { name: "My requests", level: 1 })).toBeInTheDocument();
    expect(screen.getByText("You have not made any requests")).toBeInTheDocument();
  });

  it("shows each kind of request in words, with its workspace, subject, reason and a status written out", async () => {
    mine = [
      entry({ id: "a", kind: "add_member" }),
      entry({ id: "b", kind: "remove_member", subject_name: null, subject_email: "dan@example.com", reason: "Left the team" }),
      entry({ id: "c", kind: "create_agent", agent_name: "Triage", agent_purpose: "Sorts incoming tickets", subject_email: null, subject_name: null, reason: "Too many tickets" }),
      entry({ id: "d", kind: "delete_agent", agent_name: "Old bot", subject_email: null, subject_name: null, reason: "Retired" })
    ];
    await show();
    const list = screen.getByRole("list", { name: "Your requests" });
    const cards = within(list).getAllByRole("article");
    expect(cards).toHaveLength(4);
    expect(within(cards[0]).getByRole("heading", { name: "Add a person" })).toBeInTheDocument();
    expect(within(cards[0]).getByText("Finance")).toBeInTheDocument();
    expect(within(cards[0]).getByText("Bob Roy (bob@example.com)")).toBeInTheDocument();
    expect(within(cards[0]).getByText("He joins the team")).toBeInTheDocument();
    expect(within(cards[0]).getByText("Pending")).toBeInTheDocument();
    expect(within(cards[0]).getByText(formatDateTime("2026-11-02T09:00:00Z"))).toBeInTheDocument();
    expect(within(cards[1]).getByRole("heading", { name: "Remove a person" })).toBeInTheDocument();
    expect(within(cards[1]).getByText("dan@example.com")).toBeInTheDocument();
    expect(within(cards[2]).getByRole("heading", { name: "Create an agent" })).toBeInTheDocument();
    expect(within(cards[2]).getByText("Triage")).toBeInTheDocument();
    expect(within(cards[2]).getByText("Sorts incoming tickets")).toBeInTheDocument();
    expect(within(cards[3]).getByRole("heading", { name: "Delete an agent" })).toBeInTheDocument();
    expect(within(cards[3]).getByText("Old bot")).toBeInTheDocument();
  });

  it("does not show the requester to the requester", async () => {
    mine = [entry()];
    await show();
    expect(screen.queryByText("Requested by")).toBeNull();
  });

  it("says who decided, when, and the note, for approved and rejected requests", async () => {
    const decided = { decided_by: "u2", decided_by_name: "Grace Hopper", decided_at: "2026-11-03T10:00:00Z" };
    mine = [
      entry({ id: "a", status: "approved", outcome: "granted", ...decided, decision_note: "Welcome aboard" }),
      entry({ id: "b", status: "rejected", ...decided, decision_note: "Ask HR first" })
    ];
    await show();
    const [approved, rejected] = screen.getAllByRole("article");
    expect(within(approved).getByText("Approved", { selector: ".request-status" })).toBeInTheDocument();
    expect(within(approved).getByText(decisionText(entry({ status: "approved", ...decided })))).toBeInTheDocument();
    expect(within(approved).getByText("Added to the workspace")).toBeInTheDocument();
    expect(within(approved).getByText("Note: Welcome aboard")).toBeInTheDocument();
    expect(within(rejected).getByText("Rejected", { selector: ".request-status" })).toBeInTheDocument();
    expect(within(rejected).getByText(/Rejected by Grace Hopper/)).toBeInTheDocument();
    expect(within(rejected).getByText("Note: Ask HR first")).toBeInTheDocument();
  });

  it("words every outcome", async () => {
    const approved = { status: "approved" as const, decided_by_name: "Grace", decided_at: "2026-11-03T10:00:00Z" };
    mine = [
      entry({ id: "1", ...approved, outcome: "invited", waiting_for_sign_in: true }),
      entry({ id: "2", ...approved, kind: "remove_member", outcome: "removed" }),
      entry({ id: "3", ...approved, kind: "create_agent", agent_name: "Triage", outcome: "agent_to_build" }),
      entry({ id: "4", ...approved, kind: "delete_agent", agent_name: "Old", outcome: "agent_to_delete" })
    ];
    await show();
    expect(screen.getByText(INVITED_TEXT)).toBeInTheDocument();
    expect(screen.getByText("Removed from the workspace")).toBeInTheDocument();
    expect(screen.getByText("Approved: an administrator will build the agent")).toBeInTheDocument();
    expect(screen.getByText("Approved: an administrator will delete the agent")).toBeInTheDocument();
  });

  it("says when the list could not be loaded, and tries again", async () => {
    mine = new ApiError("down", 503);
    await show();
    expect(screen.getByRole("alert")).toHaveTextContent(/temporarily unavailable/i);
    mine = [entry()];
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await screen.findByRole("article");
  });

  it("uses no emoji or images of its own", async () => {
    mine = [entry()];
    await show();
    expect(document.querySelector("img")).toBeNull();
  });
});

describe("RequestsPage: who may make a request", () => {
  it("offers no form to someone who owns no workspace, and explains the list", async () => {
    workspaces = [workspace("p3", "Legal", false)];
    await show();
    expect(screen.queryByRole("form", { name: "New request" })).toBeNull();
    expect(screen.getByText("You have not made any requests")).toBeInTheDocument();
  });

  it("offers no form when the workspaces could not be read", async () => {
    workspaces = new ApiError("Workspaces are not enabled.", 503);
    await show();
    expect(screen.queryByRole("form", { name: "New request" })).toBeNull();
  });

  it("offers only the workspaces the person owns", async () => {
    await show();
    const options = within(within(form()).getByLabelText("Workspace")).getAllByRole("option").map((option) => option.textContent);
    expect(options).toEqual(["Choose a workspace", "Finance", "People"]);
  });

  it("chooses the workspace for someone who owns only one", async () => {
    workspaces = [workspace("p1", "Finance", true), workspace("p3", "Legal", false)];
    await show();
    expect(within(form()).getByLabelText("Workspace")).toHaveValue("p1");
  });
});

describe("RequestsPage: the form", () => {
  it("shows the fields of each kind", async () => {
    await show();
    expect(within(form()).getByLabelText("Email address of the person")).toBeInTheDocument();
    expect(within(form()).getByLabelText("Name of the person (optional)")).toBeInTheDocument();
    choose("What do you need?", "remove_member");
    expect(within(form()).getByLabelText("Person to remove")).toBeInTheDocument();
    expect(within(form()).queryByLabelText("Email address of the person")).toBeNull();
    choose("What do you need?", "create_agent");
    expect(within(form()).getByLabelText("Name for the agent")).toBeInTheDocument();
    expect(within(form()).getByLabelText("What the agent is for")).toBeInTheDocument();
    choose("What do you need?", "delete_agent");
    expect(within(form()).getByLabelText("Agent to delete")).toBeInTheDocument();
    expect(within(form()).queryByLabelText("Name of the agent to delete")).toBeNull();
    expect(within(form()).queryByLabelText("What the agent is for")).toBeNull();
  });

  it("shows the minimum length of the reason", async () => {
    await show();
    expect(within(form()).getByText(new RegExp(`At least ${REASON_MIN} characters`))).toBeInTheDocument();
  });

  it("explains what is missing, field by field, and sends nothing", async () => {
    await show();
    fireEvent.click(within(form()).getByRole("button", { name: "Send request" }));
    expect(within(form()).getByText("Choose a workspace.")).toBeInTheDocument();
    expect(within(form()).getByText("Enter the person's email address.")).toBeInTheDocument();
    expect(within(form()).getByText(/reason of at least 5/)).toBeInTheDocument();
    expect(within(form()).getByLabelText("Email address of the person")).toBeInvalid();
    expect(posted()).toEqual([]);
  });

  it("rejects a reason that is too short and a bad address", async () => {
    await show();
    choose("Workspace", "p1");
    type("Email address of the person", "bob");
    type("Reason", "abcd");
    fireEvent.click(within(form()).getByRole("button", { name: "Send request" }));
    expect(within(form()).getByText("Enter a valid email address.")).toBeInTheDocument();
    expect(within(form()).getByText(/reason of at least 5/)).toBeInTheDocument();
    expect(posted()).toEqual([]);
  });

  it("asks for an agent's name and purpose", async () => {
    await show();
    choose("What do you need?", "create_agent");
    choose("Workspace", "p1");
    type("Reason", "We need it");
    type("Name for the agent", "T");
    type("What the agent is for", "short");
    fireEvent.click(within(form()).getByRole("button", { name: "Send request" }));
    expect(within(form()).getByText(/at least 2 characters/)).toBeInTheDocument();
    expect(within(form()).getAllByText(/at least 10 characters/).length).toBeGreaterThan(0);
    expect(posted()).toEqual([]);
  });

  it("asks for the person when removing, and lists only plain members", async () => {
    await show();
    choose("What do you need?", "remove_member");
    choose("Workspace", "p1");
    const select = await within(form()).findByLabelText("Person to remove");
    await waitFor(() => expect(select).not.toBeDisabled());
    expect(within(select).getAllByRole("option").map((option) => option.textContent)).toEqual(["Choose a person", "Bob Roy (bob@example.com)"]);
    type("Reason", "Left the team");
    fireEvent.click(within(form()).getByRole("button", { name: "Send request" }));
    expect(within(form()).getByText("Choose the person to remove.")).toBeInTheDocument();
    expect(posted()).toEqual([]);
  });

  it("says when nobody in the workspace can be removed", async () => {
    await show();
    choose("What do you need?", "remove_member");
    choose("Workspace", "p2");
    await screen.findByText(/Nobody in this workspace holds a role of their own/);
    expect(within(form()).getByLabelText("Person to remove")).toBeDisabled();
  });

  it("sends an add-person request, then clears the form, confirms, and refreshes the list", async () => {
    await show();
    choose("Workspace", "p1");
    type("Email address of the person", " bob@example.com ");
    type("Name of the person (optional)", "Bob Roy");
    type("Reason", "He joins the team");
    fireEvent.click(within(form()).getByRole("button", { name: "Send request" }));
    await screen.findByText(/Request sent/);
    expect(posted()).toEqual([["/projects/p1/access-requests", { kind: "add_member", reason: "He joins the team", subject_email: "bob@example.com", subject_name: "Bob Roy" }]]);
    expect(within(form()).getByLabelText("Email address of the person")).toHaveValue("");
    expect(within(form()).getByLabelText("Workspace")).toHaveValue("p1");
    await waitFor(() => expect(screen.getAllByRole("article")).toHaveLength(1));
    expect(calls().filter((call) => call === "GET /access-requests/mine")).toHaveLength(2);
  });

  it("sends a remove-person request with the person's id", async () => {
    await show();
    choose("What do you need?", "remove_member");
    choose("Workspace", "p1");
    const select = await within(form()).findByLabelText("Person to remove");
    await waitFor(() => expect(select).not.toBeDisabled());
    choose("Person to remove", "u2");
    type("Reason", "Left the team");
    fireEvent.click(within(form()).getByRole("button", { name: "Send request" }));
    await screen.findByText(/Request sent/);
    expect(posted()).toEqual([["/projects/p1/access-requests", { kind: "remove_member", reason: "Left the team", subject_user_id: "u2" }]]);
  });

  it("sends create-agent and delete-agent requests", async () => {
    await show();
    choose("What do you need?", "create_agent");
    choose("Workspace", "p2");
    type("Name for the agent", "Triage");
    type("What the agent is for", "Sorts incoming tickets");
    type("Reason", "Too many tickets");
    fireEvent.click(within(form()).getByRole("button", { name: "Send request" }));
    await screen.findByText(/Request sent/);
    choose("What do you need?", "delete_agent");
    const agentSelect = within(form()).getByLabelText("Agent to delete");
    await waitFor(() => expect(agentSelect).not.toBeDisabled());
    choose("Agent to delete", "old-bot");
    type("Reason", "Retired for good");
    fireEvent.click(within(form()).getByRole("button", { name: "Send request" }));
    await waitFor(() => expect(posted()).toHaveLength(2));
    expect(posted()[0]).toEqual(["/projects/p2/access-requests", { kind: "create_agent", reason: "Too many tickets", agent_name: "Triage", agent_purpose: "Sorts incoming tickets" }]);
    expect(posted()[1]).toEqual(["/projects/p2/access-requests", { kind: "delete_agent", reason: "Retired for good", agent_name: "old-bot" }]);
  });

  it("shows the server's explanation inline, keeps what was typed, and does not refresh the list", async () => {
    onSubmit = () => { throw new ApiError("There is already an open request for this person.", 409); };
    await show();
    choose("Workspace", "p1");
    type("Email address of the person", "bob@example.com");
    type("Reason", "He joins the team");
    fireEvent.click(within(form()).getByRole("button", { name: "Send request" }));
    expect(await screen.findByText("There is already an open request for this person.")).toBeInTheDocument();
    expect(within(form()).getByLabelText("Email address of the person")).toHaveValue("bob@example.com");
    expect(within(form()).getByLabelText("Reason")).toHaveValue("He joins the team");
    expect(calls().filter((call) => call === "GET /access-requests/mine")).toHaveLength(1);
    expect(within(form()).getByRole("button", { name: "Send request" })).toBeEnabled();
  });

  it("shows a validation message from the server (422) and a refusal (403)", async () => {
    onSubmit = () => { throw new ApiError("That address belongs to another organization.", 422); };
    await show();
    choose("Workspace", "p1");
    type("Email address of the person", "bob@example.com");
    type("Reason", "He joins the team");
    fireEvent.click(within(form()).getByRole("button", { name: "Send request" }));
    expect(await screen.findByText("That address belongs to another organization.")).toBeInTheDocument();
    onSubmit = () => { throw new ApiError("Forbidden", 403); };
    fireEvent.click(within(form()).getByRole("button", { name: "Send request" }));
    expect(await screen.findByText(/Only an owner of this workspace/)).toBeInTheDocument();
  });

  it("disables the button while the request is in flight", async () => {
    let finish: (value: AccessRequest) => void = () => undefined;
    const pending = new Promise<AccessRequest>((resolve) => { finish = resolve; });
    const original = apiRequest.getMockImplementation()!;
    apiRequest.mockImplementation(async (path: string, init?: RequestInit) => (init?.method === "POST" ? pending : original(path, init)));
    await show();
    choose("Workspace", "p1");
    type("Email address of the person", "bob@example.com");
    type("Reason", "He joins the team");
    fireEvent.click(within(form()).getByRole("button", { name: "Send request" }));
    expect(await within(form()).findByRole("button", { name: "Sending…" })).toBeDisabled();
    finish(entry());
    await screen.findByText(/Request sent/);
  });
});

describe("RequestsPage: deleting an agent", () => {
  const agentOptions = () => within(within(form()).getByLabelText("Agent to delete")).getAllByRole("option").map((option) => option.textContent);

  it("offers only the agents of the chosen workspace, and no free text", async () => {
    await show();
    choose("What do you need?", "delete_agent");
    expect(within(form()).getByLabelText("Agent to delete")).toBeDisabled();
    expect(agentOptions()).toEqual(["Choose a workspace first"]);
    choose("Workspace", "p1");
    await waitFor(() => expect(within(form()).getByLabelText("Agent to delete")).not.toBeDisabled());
    expect(agentOptions()).toEqual(["Choose an agent", "billing-bot", "triage"]);
    expect(within(form()).queryByRole("textbox", { name: /agent to delete/i })).toBeNull();
    choose("Workspace", "p2");
    await waitFor(() => expect(agentOptions()).toEqual(["Choose an agent", "old-bot"]));
  });

  it("clears the chosen agent when the workspace changes, and asks for one before sending", async () => {
    await show();
    choose("What do you need?", "delete_agent");
    choose("Workspace", "p1");
    await waitFor(() => expect(within(form()).getByLabelText("Agent to delete")).not.toBeDisabled());
    choose("Agent to delete", "triage");
    choose("Workspace", "p2");
    expect(within(form()).getByLabelText("Agent to delete")).toHaveValue("");
    type("Reason", "Retired for good");
    fireEvent.click(within(form()).getByRole("button", { name: "Send request" }));
    expect(within(form()).getByText("Choose the agent to delete.")).toBeInTheDocument();
    expect(posted()).toEqual([]);
  });

  it("says so when the workspace has no agents", async () => {
    workspaces = [workspace("p1", "Finance", true), workspace("p9", "Empty", true)];
    await show();
    choose("What do you need?", "delete_agent");
    choose("Workspace", "p9");
    expect(await within(form()).findByText("This workspace has no agents.")).toBeInTheDocument();
    expect(within(form()).getByLabelText("Agent to delete")).toBeDisabled();
  });

  it("says when the agents could not be read", async () => {
    agents = new ApiError("down", 503);
    await show();
    choose("What do you need?", "delete_agent");
    choose("Workspace", "p1");
    expect(await within(form()).findByText(/temporarily unavailable/i)).toBeInTheDocument();
  });

  it("asks for no agents while the kind is not delete", async () => {
    await show();
    choose("Workspace", "p1");
    expect(calls()).not.toContain("GET /agents");
  });
});

describe("RequestsPage: agent requests after approval", () => {
  const approved = { status: "approved" as const, decided_by_name: "Grace", decided_at: "2026-11-03T10:00:00Z" };

  it("says an administrator will build the agent until they have, then which agent was built", async () => {
    mine = [
      entry({ id: "a", ...approved, kind: "create_agent", agent_name: "Triage", outcome: "agent_to_build" }),
      entry({ id: "b", ...approved, kind: "create_agent", agent_name: "Helper", outcome: "agent_to_build", fulfilled_agent: "helper", fulfilled_at: "2026-11-04T09:00:00Z" })
    ];
    await show();
    const [waiting, built] = screen.getAllByRole("article");
    expect(within(waiting).getByText("Approved: an administrator will build the agent")).toBeInTheDocument();
    expect(within(built).getByText("Built: helper")).toBeInTheDocument();
    expect(within(built).queryByText(/will build/)).toBeNull();
  });

  it("says an administrator will delete the agent until they have, then which agent was deleted", async () => {
    mine = [
      entry({ id: "a", ...approved, kind: "delete_agent", agent_name: "old-bot", outcome: "agent_to_delete" }),
      entry({ id: "b", ...approved, kind: "delete_agent", agent_name: "triage", outcome: "agent_to_delete", fulfilled_agent: "triage", fulfilled_at: "2026-11-04T09:00:00Z" })
    ];
    await show();
    const [waiting, deleted] = screen.getAllByRole("article");
    expect(within(waiting).getByText("Approved: an administrator will delete the agent")).toBeInTheDocument();
    expect(within(deleted).getByText("Deleted: triage")).toBeInTheDocument();
  });

  it("offers a member no button to build or delete", async () => {
    mine = [entry({ id: "a", ...approved, kind: "create_agent", agent_name: "Triage", outcome: "agent_to_build" })];
    await show();
    expect(screen.queryByRole("link")).toBeNull();
  });
});
