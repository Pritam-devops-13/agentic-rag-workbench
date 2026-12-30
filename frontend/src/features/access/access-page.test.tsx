import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { WorkspaceUserProvider } from "@/hooks/use-workspace-user";
import { ApiError } from "@/lib/api";
import { SNAPSHOT } from "@/lib/access-matrix-fixture";
import type { AccessMatrixSnapshot } from "@/lib/access-matrix";
import type { AccessModel, OrgGroupOverview, OrgMember } from "@/lib/types";

import AccessPage from "./access-page";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const PEOPLE: OrgMember[] = [
  { user_id: "root", name: "Root Admin", email: "root@example.com", role: "admin" },
  { user_id: "bob", name: "Bob Roy", email: "bob@example.com", role: "member" }
];
const GROUPS: OrgGroupOverview[] = [{ id: "group_fin", name: "Finance", description: "", member_ids: ["bob"] }];
const MODEL: AccessModel = {
  resource_types: [{ slug: "organization", parent: null }],
  roles: [
    { slug: "admin", name: "Admin", resource_type: "organization", permissions: [], assignable: true },
    { slug: "member", name: "Member", resource_type: "organization", permissions: ["documents:read"], assignable: true },
    { slug: "conversation-viewer", name: "conversation-viewer", resource_type: "conversation", permissions: ["conversation:read"], assignable: false }
  ],
  shared_conversations: 2
};

// root is an administrator; bob is a member of the group "Finance team" that holds Finance; eve is a member in no workspace.
let MATRIX: AccessMatrixSnapshot | Error = SNAPSHOT;

function open() {
  return render(
    <WorkspaceUserProvider user={{ workos_id: "root", tenant_id: "org_1", role: "admin", features: { access_admin: true } }}>
      <AccessPage />
    </WorkspaceUserProvider>
  );
}

function serve(over: (path: string, init?: RequestInit) => unknown = () => undefined) {
  apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
    const custom = over(path, init);
    if (custom instanceof Error) throw custom;
    if (custom !== undefined) return custom;
    if (path === "/org/members") return PEOPLE;
    if (path === "/org/model") return MODEL;
    if (path === "/org/groups/overview") return GROUPS;
    if (path === "/org/access/matrix") {
      if (MATRIX instanceof Error) throw MATRIX;
      return MATRIX;
    }
    return undefined;
  });
}

beforeEach(() => {
  apiRequest.mockReset();
  MATRIX = SNAPSHOT;
});
afterEach(cleanup);

describe("AccessPage", () => {
  it("lists the people with their roles and treats the signed-in user as themselves", async () => {
    serve();
    open();
    const row = (await screen.findByText("Bob Roy")).closest("tr") as HTMLElement;
    expect((within(row).getByLabelText("Role of Bob Roy") as HTMLSelectElement).value).toBe("member");
    const self = screen.getByText("Root Admin").closest("tr") as HTMLElement;
    expect(within(self).getByLabelText("Role of Root Admin")).toBeDisabled();
  });

  it("has the People, Groups, Invitations and Waiting for access tabs (the access overview is its own page)", async () => {
    serve();
    open();
    await screen.findByText("Bob Roy");
    expect(screen.getAllByRole("tab").map((tab) => tab.textContent)).toEqual(["People2", "Groups", "Invitations", "Waiting for access0"]);
    expect(screen.queryByRole("tab", { name: /Access map/ })).not.toBeInTheDocument();
  });

  it("changes a role and tells the administrator when it takes full effect", async () => {
    serve((path, init) => (init?.method === "PATCH" ? { ...PEOPLE[1], role: "admin" } : undefined));
    open();
    const row = (await screen.findByText("Bob Roy")).closest("tr") as HTMLElement;

    fireEvent.change(within(row).getByLabelText("Role of Bob Roy"), { target: { value: "admin" } });

    expect(await screen.findByText(/Bob Roy is now admin/)).toBeInTheDocument();
    expect(screen.getByText(/five minutes/)).toBeInTheDocument();
    expect(apiRequest).toHaveBeenCalledWith("/org/members/bob", { method: "PATCH", body: JSON.stringify({ role: "admin" }) });
  });

  it("removes a person only after the confirmation", async () => {
    serve();
    open();
    const row = (await screen.findByText("Bob Roy")).closest("tr") as HTMLElement;
    fireEvent.click(within(row).getByRole("button", { name: "Remove Bob Roy" }));
    expect(apiRequest).not.toHaveBeenCalledWith("/org/members/bob", expect.anything());

    fireEvent.click(screen.getByRole("button", { name: "Remove Bob Roy" }));

    await waitFor(() => expect(screen.queryByText("Bob Roy")).not.toBeInTheDocument());
    expect(apiRequest).toHaveBeenCalledWith("/org/members/bob", { method: "DELETE" });
  });

  it("shows the server's reason when a change is refused and keeps the role", async () => {
    serve((path, init) => (init?.method === "PATCH" ? new ApiError("The organization must keep at least one administrator.", 409) : undefined));
    open();
    const row = (await screen.findByText("Bob Roy")).closest("tr") as HTMLElement;
    fireEvent.change(within(row).getByLabelText("Role of Bob Roy"), { target: { value: "admin" } });
    expect(await screen.findByText("The organization must keep at least one administrator.")).toBeInTheDocument();
    expect((within(row).getByLabelText("Role of Bob Roy") as HTMLSelectElement).value).toBe("member");
  });

  it("still lists people when the model fails, says so, and shows the roles as text", async () => {
    serve((path) => (path === "/org/model" ? new ApiError("The access model needs WorkOS authentication.", 503) : undefined));
    open();
    expect(await screen.findByText("Bob Roy")).toBeInTheDocument();
    expect(screen.getByText(/The access model needs WorkOS authentication\./)).toBeInTheDocument();
    expect(screen.queryByLabelText("Role of Bob Roy")).not.toBeInTheDocument();
    const row = screen.getByText("Bob Roy").closest("tr") as HTMLElement;
    expect(within(row).getByText("member")).toBeInTheDocument();
  });

  it("shows an error and no people when the list cannot be loaded", async () => {
    serve((path) => (path === "/org/members" ? new ApiError("The list of people is temporarily unavailable.", 503) : undefined));
    open();
    expect(await screen.findByText("The list of people is temporarily unavailable.")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("lists the groups on their own tab and adds a person to one", async () => {
    serve();
    open();
    await screen.findByText("Bob Roy");
    fireEvent.click(screen.getByRole("tab", { name: "Groups" }));
    const card = await screen.findByRole("listitem", { name: "Group Finance" });
    expect(within(card).getByText("Bob Roy")).toBeInTheDocument();

    fireEvent.change(within(card).getByLabelText("Add someone to Finance"), { target: { value: "root" } });
    fireEvent.click(within(card).getByRole("button", { name: "Add" }));

    expect(await screen.findByText(/Root Admin is now in Finance/)).toBeInTheDocument();
    expect(apiRequest).toHaveBeenCalledWith("/org/groups/group_fin/members/root", { method: "PUT" });
  });

  it("creates a group and shows it", async () => {
    serve((path, init) => (init?.method === "POST" ? { id: "group_legal", name: "Legal", description: "" } : undefined));
    open();
    await screen.findByText("Bob Roy");
    fireEvent.click(screen.getByRole("tab", { name: "Groups" }));
    fireEvent.change(await screen.findByLabelText("New group"), { target: { value: "Legal" } });
    fireEvent.click(screen.getByRole("button", { name: "Create group" }));
    expect(await screen.findByRole("listitem", { name: "Group Legal" })).toBeInTheDocument();
  });

  it("still lists people when groups fail, and says so on the Groups tab only", async () => {
    serve((path) => (path === "/org/groups/overview" ? new ApiError("Groups need WorkOS authentication.", 503) : undefined));
    open();
    expect(await screen.findByText("Bob Roy")).toBeInTheDocument();
    expect(screen.queryByText("Groups need WorkOS authentication.")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: "Groups" }));
    expect(await screen.findByText("Groups need WorkOS authentication.")).toBeInTheDocument();
    expect(screen.queryByLabelText("New group")).not.toBeInTheDocument();
  });

  describe("where people are", () => {
    const EVE: OrgMember = { user_id: "eve", name: "Eve Park", email: "eve@example.com", role: "member" };
    const withEve = (): AccessMatrixSnapshot => ({
      ...SNAPSHOT,
      people: [
        { id: "root", membership_id: "om_root", name: "Root Admin", email: "root@example.com", org_role: "admin" },
        { id: "bob", membership_id: "om_bob", name: "Bob Roy", email: "bob@example.com", org_role: "member" },
        { id: "eve", membership_id: "om_eve", name: "Eve Park", email: "eve@example.com", org_role: "member" }
      ]
    });
    const serveWithEve = () => serve((path) => (path === "/org/members" ? [...PEOPLE, EVE] : undefined));

    it("shows the workspaces of each person, the role a group gives them, and All workspaces for an administrator", async () => {
      MATRIX = withEve();
      serveWithEve();
      open();
      const bob = (await screen.findByText("Bob Roy")).closest("tr") as HTMLElement;
      await waitFor(() => expect(within(bob).getByText("Finance (viewer, via Finance team)")).toBeInTheDocument());
      expect(within(screen.getByText("Root Admin").closest("tr") as HTMLElement).getByText("All workspaces")).toBeInTheDocument();
      expect(within(screen.getByText("Eve Park").closest("tr") as HTMLElement).getByText("No workspace yet")).toBeInTheDocument();
    });

    it("lists only members in no workspace under Waiting for access, with the hint, and counts them", async () => {
      MATRIX = withEve();
      serveWithEve();
      open();
      await screen.findByText("Bob Roy");
      const tab = await screen.findByRole("tab", { name: "Waiting for access1" });
      fireEvent.click(tab);
      expect(screen.getByText(/can sign in and use Chat only/)).toBeInTheDocument();
      expect(screen.getByText("Eve Park")).toBeInTheDocument();
      expect(screen.queryByText("Bob Roy")).toBeNull();
      expect(screen.queryByText("Root Admin")).toBeNull();
    });

    it("says no one is waiting when everyone has a workspace", async () => {
      serve();
      open();
      await screen.findByText("Bob Roy");
      fireEvent.click(await screen.findByRole("tab", { name: "Waiting for access0" }));
      expect(screen.getByText("No one is waiting. Everyone who can sign in is in a workspace.")).toBeInTheDocument();
    });

    it("keeps the People table working when the overview cannot be read", async () => {
      MATRIX = new Error("The access overview could not be loaded.");
      serve();
      open();
      const bob = (await screen.findByText("Bob Roy")).closest("tr") as HTMLElement;
      expect(within(bob).getByLabelText("Role of Bob Roy")).toBeInTheDocument();
      await waitFor(() => expect(within(bob).getByText("Unavailable")).toBeInTheDocument());
      fireEvent.click(screen.getByRole("tab", { name: "Waiting for access" }));
      expect(screen.getByText(/could not be worked out/)).toBeInTheDocument();
    });
  });
});
