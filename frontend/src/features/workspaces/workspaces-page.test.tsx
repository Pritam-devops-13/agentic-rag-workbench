import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { WorkspaceUserProvider } from "@/hooks/use-workspace-user";
import { ApiError } from "@/lib/api";
import type { Workspace } from "@/lib/channels";
import type { Collection } from "@/lib/collections";
import type { RegistryAgent } from "@/lib/types";

import WorkspacesPage from "./workspaces-page";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const space = (id: string, name: string, over: Partial<Workspace> = {}): Workspace => ({ id, name, description: "", collection_count: 0, watch_collection_id: null, ...over });
const col = (id: string, name: string, project_id: string, document_count = 0): Collection => ({ id, name, project_id, document_count });
const agent = (name: string, project_id: string | null): RegistryAgent => ({ name, description: "x", version: 1, handoff_mode: "none", handoffs: [], tools: [], model: null, source: "organization", model_id: null, project_id });

let workspaces: Workspace[];
let collections: Collection[];
let agents: RegistryAgent[];
let people: Record<string, unknown[] | Error>;
let orgPeople: Array<{ user_id: string; name: string; email: string; role: string | null }>;
let refusal: Record<string, Error>;

function serve() {
  apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const key = `${method} ${path}`;
    if (refusal[key]) throw refusal[key];
    if (key === "GET /projects") return workspaces;
    if (key === "GET /rag/collections") return collections;
    if (key === "GET /agents") return agents;
    if (key === "GET /org/members") return orgPeople;
    const membersPost = path.match(/^\/projects\/([^/]+)\/members$/);
    if (membersPost && method === "POST") {
      const body = JSON.parse(String(init?.body));
      const known = orgPeople.find((person) => person.user_id === body.user_id);
      const list = (people[membersPost[1]] as Array<{ user_id: string; role: string }> | undefined) ?? [];
      const row = { user_id: body.user_id, name: known?.name, email: known?.email, role: body.role };
      people[membersPost[1]] = [...list.filter((item) => item.user_id !== body.user_id), row];
      return row;
    }
    const memberDelete = path.match(/^\/projects\/([^/]+)\/members\/([^/]+)$/);
    if (memberDelete && method === "DELETE") { people[memberDelete[1]] = ((people[memberDelete[1]] as Array<{ user_id: string }> | undefined) ?? []).filter((item) => item.user_id !== memberDelete[2]); return undefined; }
    const members = path.match(/^\/projects\/([^/]+)\/members$/);
    if (members && method === "GET") { const found = people[members[1]] ?? []; if (found instanceof Error) throw found; return found; }
    if (key === "POST /projects") { const body = JSON.parse(String(init?.body)); const made = space("new1", body.name, { description: body.description }); workspaces = [...workspaces, made]; return made; }
    const patch = path.match(/^\/projects\/([^/]+)$/);
    if (patch && method === "PATCH") { const body = JSON.parse(String(init?.body)); workspaces = workspaces.map((item) => (item.id === patch[1] ? { ...item, ...body } : item)); return workspaces.find((item) => item.id === patch[1]); }
    if (patch && method === "DELETE") { workspaces = workspaces.filter((item) => item.id !== patch[1]); return undefined; }
    const coll = path.match(/^\/rag\/collections\/([^/]+)$/);
    if (coll && method === "PATCH") { const body = JSON.parse(String(init?.body)); collections = collections.map((item) => (item.id === coll[1] ? { ...item, name: body.name } : item)); return collections.find((item) => item.id === coll[1]); }
    if (coll && method === "DELETE") { collections = collections.filter((item) => item.id !== coll[1]); return undefined; }
    throw new Error(`unexpected ${key}`);
  });
}

function open(admin = true) {
  return render(
    <WorkspaceUserProvider user={{ workos_id: "u1", tenant_id: "org_1", role: admin ? "admin" : "member", features: { access_admin: admin } }}>
      <WorkspacesPage />
    </WorkspaceUserProvider>
  );
}
const openWorkspace = async (name: string) => { fireEvent.click(await screen.findByRole("button", { name: `Open workspace ${name}` })); return screen.findByRole("heading", { name, level: 1 }); };
const called = (method: string, path: string) => apiRequest.mock.calls.find(([p, init]) => p === path && ((init as RequestInit | undefined)?.method ?? "GET") === method);

beforeEach(() => {
  apiRequest.mockReset();
  workspaces = [space("p1", "Finance", { description: "Budgets", watch_collection_id: "w1" }), space("p2", "Legal")];
  collections = [col("w1", "Watched files - Finance", "p1"), col("c1", "Reports", "p1", 3), col("c2", "Drafts", "p1"), col("c3", "Contracts", "p2")];
  agents = [agent("ledger", "p1"), agent("closer", "p1"), agent("counsel", "p2"), agent("general", null)];
  people = { p1: [{ user_id: "bob", name: "Bob", email: "bob@x.io", role: "member" }, { user_id: "dan", name: "Dan", email: "dan@x.io", role: "owner" }] };
  orgPeople = [
    { user_id: "bob", name: "Bob", email: "bob@x.io", role: "member" },
    { user_id: "dan", name: "Dan", email: "dan@x.io", role: "member" },
    { user_id: "eve", name: "Eve Ng", email: "eve@x.io", role: "member" },
    { user_id: "fay", name: "Fay Roy", email: "fay@work.io", role: "member" }
  ];
  refusal = {};
  serve();
});
afterEach(cleanup);

describe("Workspaces page", () => {
  it("tells anyone who is not an administrator, and asks the API for nothing", () => {
    open(false);
    expect(screen.getByRole("alert")).toHaveTextContent("Only administrators can manage workspaces");
    expect(apiRequest).not.toHaveBeenCalled();
  });

  it("shows three stats on each card with their counts and labels", async () => {
    open();
    const finance = (await screen.findByRole("button", { name: "Open workspace Finance" })).closest("li") as HTMLElement;
    await waitFor(() => expect(within(finance).getByRole("button", { name: "People: 2. Open the members of Finance." })).toBeInTheDocument());
    expect(within(finance).getByRole("button", { name: "Folders: 3. Open the folders of Finance." })).toHaveTextContent("3Folders");
    expect(within(finance).getByRole("link", { name: "Agents: 2. Open the agents of Finance." })).toHaveTextContent("2Agents");
    expect(within(finance).getByRole("button", { name: "People: 2. Open the members of Finance." })).toHaveTextContent("2People");
    expect(within(finance).getByText("Budgets")).toBeInTheDocument();
    expect(within(finance).queryByText(/·/)).toBeNull();
    const legal = screen.getByRole("button", { name: "Open workspace Legal" }).closest("li") as HTMLElement;
    await waitFor(() => expect(within(legal).getByRole("button", { name: "People: 0. Open the members of Legal." })).toHaveTextContent("0People"));
    expect(within(legal).getByRole("button", { name: "Folder: 1. Open the folders of Legal." })).toHaveTextContent("1Folder");
    expect(within(legal).getByRole("link", { name: "Agent: 1. Open the agents of Legal." })).toHaveTextContent("1Agent");
    expect(within(legal).getByText("Add a description")).toBeInTheDocument();
  });

  it("uses the singular Person for one member, and mutes a zero", async () => {
    people = { p1: [{ user_id: "bob", name: "Bob", email: "bob@x.io", role: "member" }] };
    open();
    const finance = (await screen.findByRole("button", { name: "Open workspace Finance" })).closest("li") as HTMLElement;
    const one = await within(finance).findByRole("button", { name: "Person: 1. Open the members of Finance." });
    expect(one).toHaveTextContent("1Person");
    const legal = screen.getByRole("button", { name: "Open workspace Legal" }).closest("li") as HTMLElement;
    const zero = await within(legal).findByRole("button", { name: "People: 0. Open the members of Legal." });
    expect(zero.querySelector(".wsa-stat__count--zero")).not.toBeNull();
  });

  it("shows an ellipsis while a member count loads", async () => {
    open();
    const finance = (await screen.findByRole("button", { name: "Open workspace Finance" })).closest("li") as HTMLElement;
    const loading = within(finance).getByRole("button", { name: "People: loading. Open the members of Finance." });
    expect(loading).toHaveTextContent("…People");
    await within(finance).findByRole("button", { name: "People: 2. Open the members of Finance." });
  });

  it("shows a dash instead of a number for a card whose members could not be read, and keeps the others", async () => {
    refusal = { "GET /projects/p2/members": new Error("WorkOS unavailable") };
    open();
    const legal = (await screen.findByRole("button", { name: "Open workspace Legal" })).closest("li") as HTMLElement;
    const unknown = await within(legal).findByRole("button", { name: "People: unavailable. Open the members of Legal." });
    expect(unknown).toHaveTextContent("-People");
    expect(within(legal).getByRole("button", { name: "Folder: 1. Open the folders of Legal." })).toBeInTheDocument();
    const finance = screen.getByRole("button", { name: "Open workspace Finance" }).closest("li") as HTMLElement;
    await within(finance).findByRole("button", { name: "People: 2. Open the members of Finance." });
  });

  describe("stat shortcuts", () => {
    let scroll: ReturnType<typeof vi.fn>;
    beforeEach(() => { scroll = vi.fn(); Element.prototype.scrollIntoView = scroll as unknown as typeof Element.prototype.scrollIntoView; });
    afterEach(() => { vi.unstubAllGlobals(); });

    it("opens the workspace at its Folders section from the Folders stat", async () => {
      open();
      fireEvent.click(await screen.findByRole("button", { name: "Folders: 3. Open the folders of Finance." }));
      expect(await screen.findByRole("heading", { name: "Finance", level: 1 })).toBeInTheDocument();
      await waitFor(() => expect(scroll).toHaveBeenCalledTimes(1));
      expect(scroll.mock.instances[0]).toBe(screen.getByRole("region", { name: "Folders" }));
      expect(scroll).toHaveBeenCalledWith(expect.objectContaining({ block: "start" }));
    });

    it("opens the workspace at its Members section from the People stat, without smooth motion when reduced", async () => {
      vi.stubGlobal("matchMedia", vi.fn(() => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() })));
      open();
      fireEvent.click(await screen.findByRole("button", { name: /^People: .* Open the members of Finance\.$/ }));
      expect(await screen.findByRole("heading", { name: "Finance", level: 1 })).toBeInTheDocument();
      await waitFor(() => expect(scroll).toHaveBeenCalledTimes(1));
      expect(scroll.mock.instances[0]).toBe(screen.getByRole("region", { name: "Members" }));
      expect(scroll).toHaveBeenCalledWith({ block: "start", behavior: "auto" });
    });

    it("does not scroll when the card itself is opened", async () => {
      open();
      await openWorkspace("Finance");
      expect(scroll).not.toHaveBeenCalled();
    });

    it("sends the Agents stat to the agent library", async () => {
      open();
      const link = await screen.findByRole("link", { name: "Agents: 2. Open the agents of Finance." });
      expect(link).toHaveAttribute("href", "/app/agents/library");
      expect(screen.queryByRole("heading", { name: "Finance", level: 1 })).toBeNull();
    });

    it("keeps the keyboard order: open, folders, agents, people", async () => {
      open();
      const card = (await screen.findByRole("button", { name: "Open workspace Finance" })).closest("li") as HTMLElement;
      const order = Array.from(card.querySelectorAll("button, a")).map((node) => node.getAttribute("aria-label"));
      expect(order).toEqual([
        "Open workspace Finance",
        "Folders: 3. Open the folders of Finance.",
        "Agents: 2. Open the agents of Finance.",
        expect.stringMatching(/^People: .* Open the members of Finance\.$/)
      ]);
      expect(card.querySelectorAll("button button, a button, button a")).toHaveLength(0);
    });
  });

  it("shows no search box for a short list", async () => {
    open();
    await screen.findByRole("button", { name: "Open workspace Finance" });
    expect(screen.queryByRole("searchbox", { name: "Search workspaces" })).toBeNull();
  });

  it("filters by the search text and says when nothing matches, once the list is long enough to search", async () => {
    workspaces = ["Finance", "Legal", "Sales", "Support", "Research", "Ops"].map((name, index) => space(`p${index + 1}`, name));
    open();
    await screen.findByRole("button", { name: "Open workspace Finance" });
    fireEvent.change(screen.getByRole("searchbox", { name: "Search workspaces" }), { target: { value: "leg" } });
    expect(screen.queryByRole("button", { name: "Open workspace Finance" })).toBeNull();
    expect(screen.getByRole("button", { name: "Open workspace Legal" })).toBeInTheDocument();
    fireEvent.change(screen.getByRole("searchbox", { name: "Search workspaces" }), { target: { value: "zzz" } });
    expect(screen.getByText("No workspace matches")).toBeInTheDocument();
  });

  it("invites an administrator to create the first workspace", async () => {
    workspaces = [];
    open();
    expect(await screen.findByText("No workspaces yet")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "New workspace" })).toBeInTheDocument();
  });

  it("creates a workspace with a trimmed name and opens it", async () => {
    open();
    await screen.findByRole("button", { name: "Open workspace Finance" });
    fireEvent.click(screen.getByRole("button", { name: "New workspace" }));
    fireEvent.change(screen.getByLabelText("Workspace name"), { target: { value: "  Support  " } });
    fireEvent.change(screen.getByLabelText("Description (optional)"), { target: { value: "  Help desk " } });
    fireEvent.click(screen.getByRole("button", { name: "Create workspace" }));
    await screen.findByRole("heading", { name: "Support", level: 1 });
    expect(JSON.parse(String(called("POST", "/projects")![1].body))).toEqual({ name: "Support", description: "Help desk" });
  });

  it("asks for a name before calling the API, and shows the server's refusal of a taken name", async () => {
    open();
    await screen.findByRole("button", { name: "Open workspace Finance" });
    fireEvent.click(screen.getByRole("button", { name: "New workspace" }));
    fireEvent.click(screen.getByRole("button", { name: "Create workspace" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Give the workspace a name.");
    expect(called("POST", "/projects")).toBeUndefined();
    refusal["POST /projects"] = new ApiError("A workspace with that name already exists.", 409);
    fireEvent.change(screen.getByLabelText("Workspace name"), { target: { value: "Finance" } });
    fireEvent.click(screen.getByRole("button", { name: "Create workspace" }));
    expect(await screen.findByText("A workspace with that name already exists.")).toBeInTheDocument();
  });
});

describe("A workspace", () => {
  it("renames it and says it was saved, and shows a taken name's refusal", async () => {
    open();
    await openWorkspace("Finance");
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Treasury" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByRole("heading", { name: "Treasury", level: 1 });
    expect(JSON.parse(String(called("PATCH", "/projects/p1")![1].body))).toEqual({ name: "Treasury", description: "Budgets" });
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    refusal["PATCH /projects/p1"] = new ApiError("A workspace with that name already exists.", 409);
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Legal" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("A workspace with that name already exists.")).toBeInTheDocument();
  });

  it("lists who holds a role, with a pointer to where roles are changed", async () => {
    open();
    await openWorkspace("Finance");
    const section = within(await screen.findByRole("region", { name: "Members" }));
    expect(await section.findByText("Bob")).toBeInTheDocument();
    expect((section.getByLabelText("Role of Bob in Finance") as HTMLSelectElement).value).toBe("member");
    expect((section.getByLabelText("Role of Dan in Finance") as HTMLSelectElement).value).toBe("owner");
    expect(section.getByRole("link", { name: "Members" })).toHaveAttribute("href", "/app/access");
    expect(section.getByRole("link", { name: "Access overview" })).toHaveAttribute("href", "/app/access-overview");
  });

  it("shows what the workspace holds as chips in its header, the member count once it is loaded, and a character counter", async () => {
    open();
    await openWorkspace("Finance");
    const header = screen.getByLabelText("Contents");
    expect(within(header).getByText(/folders?$/)).toBeInTheDocument();
    expect(within(header).getByText(/agents?$/)).toBeInTheDocument();
    expect(await within(header).findByText(/members?$/)).toBeInTheDocument();
    expect(screen.getByText(/^\d+ \/ 500$/)).toBeInTheDocument();
  });

  it("says Unsaved changes beside Save once the details are edited", async () => {
    open();
    await openWorkspace("Finance");
    expect(screen.queryByText("Unsaved changes")).toBeNull();
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Finance team" } });
    expect(screen.getByText("Unsaved changes")).toBeInTheDocument();
  });

  it("says so when no one has a role, and when the list cannot be read", async () => {
    people = { p2: [] };
    open();
    await openWorkspace("Legal");
    expect(await screen.findByText("No direct members yet. Add the first person.")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Add person" })).toHaveLength(1); // one button: the empty state's own
    cleanup();
    people = { p1: new Error("Members are unavailable.") };
    open();
    await openWorkspace("Finance");
    expect(await screen.findByText("Members are unavailable.")).toBeInTheDocument();
  });

  describe("its members", () => {
    const membersOf = async () => { const section = within(await screen.findByRole("region", { name: "Members" })); await section.findByText("Bob"); return section; };

    it("adds a person: the picker is read when first opened, lists only people without a role here, and searches by name or e-mail", async () => {
      open();
      await openWorkspace("Finance");
      const section = await membersOf();
      expect(called("GET", "/org/members")).toBeUndefined();
      fireEvent.click(section.getByRole("button", { name: "Add person" }));
      const form = within(await screen.findByRole("form", { name: "Add a person to Finance" }));
      await form.findByText("Eve Ng");
      expect(called("GET", "/org/members")).toBeDefined();
      expect(form.getByText("Fay Roy")).toBeInTheDocument();
      expect(form.queryByRole("radio", { name: /Bob/ })).toBeNull();
      expect(form.queryByRole("radio", { name: /Dan/ })).toBeNull();
      fireEvent.change(form.getByLabelText("Find a person"), { target: { value: "work.io" } });
      expect(form.queryByText("Eve Ng")).toBeNull();
      expect(form.getByText("Fay Roy")).toBeInTheDocument();
      fireEvent.change(form.getByLabelText("Find a person"), { target: { value: "zzz" } });
      expect(form.getByText("No one matches.")).toBeInTheDocument();
    });

    it("explains the two roles and saves the chosen person with the chosen role, then lists them", async () => {
      open();
      await openWorkspace("Finance");
      const section = await membersOf();
      fireEvent.click(section.getByRole("button", { name: "Add person" }));
      const form = within(await screen.findByRole("form", { name: "Add a person to Finance" }));
      expect(form.getByText(/reads, chats, uploads and creates folders and channels/)).toBeInTheDocument();
      expect(form.getByText(/also manages the workspace's content and can request changes from an administrator/)).toBeInTheDocument();
      fireEvent.click(await form.findByRole("radio", { name: /Eve Ng/ }));
      fireEvent.change(form.getByLabelText("Role"), { target: { value: "owner" } });
      expect(called("POST", "/projects/p1/members")).toBeUndefined();
      fireEvent.click(form.getByRole("button", { name: "Save" }));
      await waitFor(() => expect(JSON.parse(String(called("POST", "/projects/p1/members")![1].body))).toEqual({ user_id: "eve", role: "owner" }));
      expect(await section.findByText("Eve Ng")).toBeInTheDocument();
      expect(screen.queryByRole("form", { name: "Add a person to Finance" })).toBeNull();
      expect((section.getByLabelText("Role of Eve Ng in Finance") as HTMLSelectElement).value).toBe("owner");
    });

    it("asks for a person before saving, and shows the server's refusal inline", async () => {
      open();
      await openWorkspace("Finance");
      const section = await membersOf();
      fireEvent.click(section.getByRole("button", { name: "Add person" }));
      const form = within(await screen.findByRole("form", { name: "Add a person to Finance" }));
      await form.findByText("Eve Ng");
      fireEvent.click(form.getByRole("button", { name: "Save" }));
      expect(form.getByRole("alert")).toHaveTextContent("Choose a person to add.");
      refusal["POST /projects/p1/members"] = new ApiError("Only an administrator can do that.", 403);
      fireEvent.click(form.getByRole("radio", { name: /Eve Ng/ }));
      fireEvent.click(form.getByRole("button", { name: "Save" }));
      expect(await form.findByText("Only an administrator can do that.")).toBeInTheDocument();
      expect(screen.getByRole("form", { name: "Add a person to Finance" })).toBeInTheDocument();
    });

    it("says when everyone already has a role here", async () => {
      orgPeople = orgPeople.slice(0, 2);
      open();
      await openWorkspace("Finance");
      const section = await membersOf();
      fireEvent.click(section.getByRole("button", { name: "Add person" }));
      expect(await screen.findByText("Everyone in the organization already has a role here.")).toBeInTheDocument();
    });

    it("stages a role change until Save, restores it on Cancel, and keeps it staged when the server refuses", async () => {
      open();
      await openWorkspace("Finance");
      const section = await membersOf();
      const select = () => section.getByLabelText("Role of Bob in Finance") as HTMLSelectElement;
      fireEvent.change(select(), { target: { value: "owner" } });
      expect(called("POST", "/projects/p1/members")).toBeUndefined();
      fireEvent.click(section.getByRole("button", { name: "Cancel: Role of Bob in Finance" }));
      expect(select().value).toBe("member");
      refusal["POST /projects/p1/members"] = new ApiError("Not allowed.", 403);
      fireEvent.change(select(), { target: { value: "owner" } });
      fireEvent.click(section.getByRole("button", { name: "Save: Role of Bob in Finance" }));
      expect(await section.findByText("Could not change Bob. Not allowed.")).toBeInTheDocument();
      expect(select().value).toBe("owner");
      expect(section.getByText("Unsaved change")).toBeInTheDocument();
      delete refusal["POST /projects/p1/members"];
      fireEvent.click(section.getByRole("button", { name: "Save: Role of Bob in Finance" }));
      await waitFor(() => expect(JSON.parse(String(called("POST", "/projects/p1/members")![1].body))).toEqual({ user_id: "bob", role: "owner" }));
      await waitFor(() => expect(section.queryByText("Unsaved change")).toBeNull());
      expect(select().value).toBe("owner");
    });

    it("removes a person only after a confirmation, and shows a refusal", async () => {
      open();
      await openWorkspace("Finance");
      const section = await membersOf();
      fireEvent.click(section.getByRole("button", { name: "Remove Bob" }));
      expect(called("DELETE", "/projects/p1/members/bob")).toBeUndefined();
      fireEvent.click(section.getByRole("button", { name: "Cancel" }));
      expect(section.getByText("Bob")).toBeInTheDocument();
      refusal["DELETE /projects/p1/members/bob"] = new ApiError("Cannot remove the last owner.", 409);
      fireEvent.click(section.getByRole("button", { name: "Remove Bob" }));
      fireEvent.click(section.getByRole("button", { name: "Remove person" }));
      expect(await section.findByText("Could not remove Bob. Cannot remove the last owner.")).toBeInTheDocument();
      delete refusal["DELETE /projects/p1/members/bob"];
      fireEvent.click(section.getByRole("button", { name: "Remove person" }));
      await waitFor(() => expect(called("DELETE", "/projects/p1/members/bob")).toBeDefined());
      await waitFor(() => expect(section.queryByText("Bob")).toBeNull());
      expect(section.getByText("Dan")).toBeInTheDocument();
    });

    it("never offers these controls to anyone who is not an administrator", () => {
      open(false);
      expect(screen.queryByRole("button", { name: "Add person" })).toBeNull();
      expect(apiRequest).not.toHaveBeenCalled();
    });
  });

  it("offers rename and delete only where they can work on its collections", async () => {
    open();
    await openWorkspace("Finance");
    const section = within(screen.getByRole("region", { name: "Folders" }));
    const watched = within(section.getByText("Watched files - Finance").closest("li") as HTMLElement);
    expect(watched.getByText("Watched folder")).toBeInTheDocument();
    expect(watched.queryByRole("button")).toBeNull();
    expect(section.getByRole("button", { name: "Rename Reports" })).toBeInTheDocument();
    expect(section.queryByRole("button", { name: "Delete Reports" })).toBeNull(); // 3 documents
    expect(section.getByRole("button", { name: "Delete Drafts" })).toBeInTheDocument();
    expect(section.queryByText("Contracts")).toBeNull(); // another workspace's
  });

  it("renames a collection", async () => {
    open();
    await openWorkspace("Finance");
    fireEvent.click(screen.getByRole("button", { name: "Rename Reports" }));
    fireEvent.change(screen.getByLabelText("New name for Reports"), { target: { value: "Quarterly" } });
    fireEvent.click(screen.getByRole("button", { name: "Save the name of Reports" }));
    expect(await screen.findByText("Quarterly")).toBeInTheDocument();
    expect(JSON.parse(String(called("PATCH", "/rag/collections/c1")![1].body))).toEqual({ name: "Quarterly" });
  });

  it("deletes an empty collection only after it is confirmed, and shows a refusal", async () => {
    open();
    await openWorkspace("Finance");
    fireEvent.click(screen.getByRole("button", { name: "Delete Drafts" }));
    expect(called("DELETE", "/rag/collections/c2")).toBeUndefined();
    refusal["DELETE /rag/collections/c2"] = new ApiError("It still holds documents.", 409);
    fireEvent.click(screen.getByRole("button", { name: "Delete folder" }));
    expect(await screen.findByText("It still holds documents.")).toBeInTheDocument();
    delete refusal["DELETE /rag/collections/c2"];
    fireEvent.click(screen.getByRole("button", { name: "Delete folder" }));
    await waitFor(() => expect(screen.queryByText("Drafts")).toBeNull());
  });

  it("deletes the workspace only when its name is typed, and returns to the list", async () => {
    open();
    await openWorkspace("Legal");
    fireEvent.click(screen.getByRole("button", { name: "Delete workspace" }));
    const confirm = screen.getByRole("button", { name: "Delete workspace for good" });
    expect(confirm).toBeDisabled();
    fireEvent.change(screen.getByLabelText(/Type Legal/), { target: { value: "Legal" } });
    expect(confirm).toBeEnabled();
    fireEvent.click(confirm);
    expect(await screen.findByText("Workspace Legal was deleted.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Open workspace Legal" })).toBeNull();
  });

  it("shows the server's refusal when the workspace is not empty", async () => {
    refusal["DELETE /projects/p1"] = new ApiError("It still holds 3 collection(s); move or delete them first.", 409);
    open();
    await openWorkspace("Finance");
    fireEvent.click(screen.getByRole("button", { name: "Delete workspace" }));
    fireEvent.change(screen.getByLabelText(/Type Finance/), { target: { value: "Finance" } });
    fireEvent.click(screen.getByRole("button", { name: "Delete workspace for good" }));
    expect(await screen.findByText("It still holds 3 collection(s); move or delete them first.")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Finance", level: 1 })).toBeInTheDocument();
  });
});
