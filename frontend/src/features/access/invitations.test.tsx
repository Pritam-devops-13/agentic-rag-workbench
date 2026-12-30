import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { WorkspaceUserProvider } from "@/hooks/use-workspace-user";
import { ApiError } from "@/lib/api";
import type { InviteResponse, Invitation } from "@/lib/invitations";
import type { AccessModel, OrgMember } from "@/lib/types";

import AccessPage from "./access-page";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const PEOPLE: OrgMember[] = [{ user_id: "root", name: "Root Admin", email: "root@example.com", role: "admin" }];
const MODEL: AccessModel = {
  resource_types: [],
  roles: [
    { slug: "admin", name: "Admin", resource_type: "organization", permissions: [], assignable: true },
    { slug: "member", name: "Member", resource_type: "organization", permissions: [], assignable: true },
    { slug: "conversation-viewer", name: "Conversation viewer", resource_type: "conversation", permissions: [], assignable: false },
    { slug: "billing", name: "Billing", resource_type: "organization", permissions: [], assignable: false }
  ],
  shared_conversations: 0
};
const invitation = (over: Partial<Invitation>): Invitation => ({ id: "inv_1", email: "ann@acme.io", role: "member", state: "pending", expires_at: "2026-11-09T10:00:00Z", created_at: "2026-11-02T10:00:00Z", invited_by: "root", ...over });

let list: Invitation[];
let onWrite: (path: string, init?: RequestInit) => unknown;

const writes = () => apiRequest.mock.calls.filter(([, init]) => init);
const lastPost = () => JSON.parse(writes().find(([path, init]) => path === "/org/invitations" && init.method === "POST")![1].body);

beforeEach(() => {
  apiRequest.mockReset();
  list = [invitation({}), invitation({ id: "inv_2", email: "ben@acme.io", role: null, state: "expired" }), invitation({ id: "inv_3", email: "cy@acme.io", role: "admin" })];
  onWrite = () => undefined;
  apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
    if (path === "/org/members") return PEOPLE;
    if (path === "/org/model") return MODEL;
    if (path === "/org/groups/overview") return [];
    if (path === "/org/invitations" && !init) return list;
    const result = onWrite(path, init);
    if (result instanceof Error) throw result;
    return result;
  });
});
afterEach(cleanup);

async function openTab() {
  render(
    <WorkspaceUserProvider user={{ workos_id: "root", tenant_id: "org_1", role: "admin", features: { access_admin: true } }}>
      <AccessPage />
    </WorkspaceUserProvider>
  );
  await screen.findByText("Root Admin");
  fireEvent.click(screen.getByRole("tab", { name: /Invitations/ }));
  return screen.findByRole("region", { name: "Invite people" });
}
const emailBox = (n: number) => screen.getByLabelText(`Email address ${n}`) as HTMLInputElement;
const type = (n: number, value: string) => fireEvent.change(emailBox(n), { target: { value } });
const sendButton = () => screen.getByRole("button", { name: /Send invitations|Sending/ });

describe("the Invitations tab", () => {
  it("is the third tab and counts only the pending invitations", async () => {
    render(
      <WorkspaceUserProvider user={{ workos_id: "root", tenant_id: "org_1", role: "admin", features: { access_admin: true } }}>
        <AccessPage />
      </WorkspaceUserProvider>
    );
    await screen.findByText("Root Admin");
    await waitFor(() => expect(screen.getByRole("tab", { name: /Invitations/ })).toHaveTextContent("Invitations2"));
    expect(screen.getAllByRole("tab").map((tab) => tab.textContent?.replace(/\d+$/, ""))).toEqual(["People", "Groups", "Invitations", "Waiting for access"]);
  });

  describe("the form", () => {
    it("starts with one empty row, a member role and nothing to send", async () => {
      await openTab();
      expect(screen.getAllByLabelText(/^Email address/)).toHaveLength(1);
      expect(screen.getByLabelText("Role for address 1")).toHaveValue("member");
      expect(sendButton()).toBeDisabled();
    });

    it("offers only the roles the API can give", async () => {
      await openTab();
      const options = within(screen.getByLabelText("Role for address 1")).getAllByRole("option").map((option) => option.textContent);
      expect(options).toEqual(["Admin", "Member"]);
      expect(within(screen.getByLabelText("Role for the pasted addresses")).getAllByRole("option")).toHaveLength(2);
    });

    it("says what is wrong with an address once the person leaves the field, and does not send it", async () => {
      await openTab();
      type(1, "a@b");
      expect(screen.queryByText("Enter a valid email address.")).toBeNull();
      fireEvent.blur(emailBox(1));
      expect(screen.getByText("Enter a valid email address.")).toBeInTheDocument();
      expect(emailBox(1)).toHaveAttribute("aria-invalid", "true");
      expect(sendButton()).toBeDisabled();
      type(1, "A@B.io ");
      expect(screen.queryByText("Enter a valid email address.")).toBeNull();
      expect(sendButton()).toBeEnabled();
    });

    it("flags an address that is in the list twice, ignoring case", async () => {
      await openTab();
      fireEvent.click(screen.getByRole("button", { name: "Add another" }));
      type(1, "a@x.io");
      type(2, "A@X.io");
      fireEvent.blur(emailBox(2));
      expect(screen.getByText("This address is already in the list.")).toBeInTheDocument();
      expect(screen.getByText("1 invitation ready")).toBeInTheDocument();
    });

    it("adds and removes rows, keeps one row when the last is removed, and stops at 50", async () => {
      await openTab();
      fireEvent.click(screen.getByRole("button", { name: "Add another" }));
      expect(screen.getAllByLabelText(/^Email address/)).toHaveLength(2);
      type(2, "keep@x.io");
      fireEvent.click(screen.getByRole("button", { name: "Remove address 1" }));
      expect(emailBox(1).value).toBe("keep@x.io");
      fireEvent.click(screen.getByRole("button", { name: "Remove address 1" }));
      expect(screen.getAllByLabelText(/^Email address/)).toHaveLength(1);
      expect(emailBox(1).value).toBe("");

      fireEvent.change(screen.getByLabelText("Paste several addresses"), { target: { value: Array.from({ length: 52 }, (_, n) => `p${n}@x.io`).join("\n") } });
      fireEvent.click(screen.getByRole("button", { name: "Add to list" }));
      expect(screen.getAllByLabelText(/^Email address/)).toHaveLength(50);
      expect(screen.getByRole("button", { name: "Add another" })).toBeDisabled();
      expect(screen.getByText(/2 did not fit: at most 50 at a time\./)).toBeInTheDocument();
    });

    it("turns pasted text into one row per distinct address with the chosen role, each still editable", async () => {
      await openTab();
      fireEvent.change(screen.getByLabelText("Paste several addresses"), { target: { value: "a@x.io, b@x.io; A@x.io\nc@x.io d@x.io" } });
      fireEvent.change(screen.getByLabelText("Role for the pasted addresses"), { target: { value: "admin" } });
      fireEvent.click(screen.getByRole("button", { name: "Add to list" }));

      expect(screen.getAllByLabelText(/^Email address/).map((input) => (input as HTMLInputElement).value)).toEqual(["a@x.io", "b@x.io", "c@x.io", "d@x.io"]);
      expect(screen.getByLabelText("Role for address 2")).toHaveValue("admin");
      expect(screen.getByLabelText("Paste several addresses")).toHaveValue("");
      expect(screen.getByText("Added 4 addresses.")).toBeInTheDocument();
      expect(screen.getByRole("note")).toHaveTextContent("Administrators can manage people, workspaces and access.");

      fireEvent.change(screen.getByLabelText("Role for address 1"), { target: { value: "member" } });
      fireEvent.change(screen.getByLabelText("Role for address 3"), { target: { value: "member" } });
      fireEvent.change(screen.getByLabelText("Role for address 4"), { target: { value: "member" } });
      fireEvent.change(screen.getByLabelText("Role for address 2"), { target: { value: "member" } });
      expect(screen.queryByRole("note")).toBeNull();
    });

    it("warns about administrators only while a row has that role", async () => {
      await openTab();
      expect(screen.queryByRole("note")).toBeNull();
      fireEvent.change(screen.getByLabelText("Role for address 1"), { target: { value: "admin" } });
      expect(screen.getByRole("note")).toBeInTheDocument();
    });
  });

  describe("sending", () => {
    const answer: InviteResponse = {
      sent: 3,
      results: [
        { email: "a@x.io", role: "admin", status: "sent", detail: "Invitation sent.", invitation_id: "i1" },
        { email: "b@x.io", role: "member", status: "already_member", detail: "b@x.io is already a member.", invitation_id: null },
        { email: "c@x.io", role: "member", status: "sent", detail: "Invitation sent.", invitation_id: "i3" },
        { email: "d@x.io", role: "member", status: "failed", detail: "WorkOS refused this address.", invitation_id: null },
        { email: "e@x.io", role: "member", status: "sent", detail: "Invitation sent.", invitation_id: "i5" }
      ]
    };

    async function fill() {
      await openTab();
      fireEvent.change(screen.getByLabelText("Paste several addresses"), { target: { value: "a@x.io b@x.io c@x.io d@x.io e@x.io" } });
      fireEvent.click(screen.getByRole("button", { name: "Add to list" }));
      fireEvent.change(screen.getByLabelText("Role for address 1"), { target: { value: "admin" } });
    }

    it("sends each row with its own role, shows a line per address in order, and keeps only the rows that were not sent", async () => {
      onWrite = () => answer;
      await fill();
      fireEvent.click(sendButton());

      const results = await screen.findByRole("status", { name: "Invitation results" });
      expect(lastPost()).toEqual({ invitations: [{ email: "a@x.io", role: "admin" }, { email: "b@x.io", role: "member" }, { email: "c@x.io", role: "member" }, { email: "d@x.io", role: "member" }, { email: "e@x.io", role: "member" }] });
      expect(within(results).getByText("3 of 5 invitations sent")).toBeInTheDocument();
      const lines = within(results).getAllByRole("listitem").map((item) => item.textContent);
      expect(lines).toEqual([
        "a@x.ioSentInvitation sent.",
        "b@x.ioAlready a memberb@x.io is already a member.",
        "c@x.ioSentInvitation sent.",
        "d@x.ioFailedWorkOS refused this address.",
        "e@x.ioSentInvitation sent."
      ]);
      expect(results.textContent).not.toMatch(/https?:|invite\/|link/i);

      await waitFor(() => expect(screen.getAllByLabelText(/^Email address/)).toHaveLength(2));
      expect(screen.getAllByLabelText(/^Email address/).map((input) => (input as HTMLInputElement).value)).toEqual(["b@x.io", "d@x.io"]);
    });

    it("reads the open invitations again quietly after sending", async () => {
      onWrite = () => answer;
      await fill();
      list = [...list, invitation({ id: "inv_9", email: "a@x.io", role: "admin" })];
      fireEvent.click(sendButton());
      expect(await screen.findByRole("rowheader", { name: "a@x.io" })).toBeInTheDocument();
      expect(screen.getByRole("rowheader", { name: "ann@acme.io" })).toBeInTheDocument();
    });

    it("keeps every row and shows the server's message when nothing could be sent", async () => {
      onWrite = () => new ApiError("WorkOS is unavailable. Nothing was sent.", 503);
      await fill();
      fireEvent.click(sendButton());
      expect(await screen.findByText("WorkOS is unavailable. Nothing was sent.")).toBeInTheDocument();
      expect(screen.getAllByLabelText(/^Email address/)).toHaveLength(5);
      expect(screen.queryByRole("status", { name: "Invitation results" })).toBeNull();
      expect(sendButton()).toBeEnabled();
    });

    it("shows a refusal of an address in plain words", async () => {
      onWrite = () => new ApiError("Enter a valid email address.", 422);
      await openTab();
      type(1, "a@x.io");
      fireEvent.click(sendButton());
      expect(await screen.findByText("Enter a valid email address.")).toBeInTheDocument();
      expect(emailBox(1).value).toBe("a@x.io");
    });

    it("can be dismissed", async () => {
      onWrite = () => ({ sent: 1, results: [answer.results[0]] });
      await openTab();
      type(1, "a@x.io");
      fireEvent.click(sendButton());
      const results = await screen.findByRole("status", { name: "Invitation results" });
      expect(within(results).getByText("1 of 1 invitation sent")).toBeInTheDocument();
      expect(emailBox(1).value).toBe(""); // sent, so gone from the form
      fireEvent.click(within(results).getByRole("button", { name: "Dismiss" }));
      expect(screen.queryByRole("status", { name: "Invitation results" })).toBeNull();
    });
  });

  describe("open invitations", () => {
    it("lists them with role, status, dates and the two actions, and says when the role is unknown", async () => {
      await openTab();
      const table = await screen.findByRole("table", { name: "Open invitations" });
      expect(within(table).getAllByRole("columnheader").map((header) => header.textContent)).toEqual(["Email", "Role", "Status", "Expires", "Sent", "Actions"]);
      const ann = within(table).getByRole("rowheader", { name: "ann@acme.io" }).closest("tr") as HTMLElement;
      expect(within(ann).getByText("Member")).toBeInTheDocument();
      expect(within(ann).getByText("Pending")).toBeInTheDocument();
      expect(ann).toHaveTextContent(/2026/);
      expect(within(ann).getByRole("button", { name: "Resend invitation to ann@acme.io" })).toBeInTheDocument();
      const ben = within(table).getByRole("rowheader", { name: "ben@acme.io" }).closest("tr") as HTMLElement;
      expect(within(ben).getByText("Unknown")).toHaveAttribute("title", "Sent from the WorkOS dashboard");
      expect(within(ben).getByText("Expired")).toBeInTheDocument();
    });

    it("says when there are none", async () => {
      list = [];
      await openTab();
      expect(await screen.findByText("No open invitations.")).toBeInTheDocument();
    });

    it("resends, says so, and keeps the rows", async () => {
      onWrite = () => invitation({});
      await openTab();
      fireEvent.click(await screen.findByRole("button", { name: "Resend invitation to ann@acme.io" }));
      expect(await screen.findByText("The invitation to ann@acme.io was sent again.")).toBeInTheDocument();
      expect(apiRequest).toHaveBeenCalledWith("/org/invitations/inv_1/resend", { method: "POST" });
      expect(screen.getByRole("rowheader", { name: "ben@acme.io" })).toBeInTheDocument();
    });

    it("shows the server's message when a resend is refused", async () => {
      onWrite = () => new ApiError("That invitation can no longer be resent. Send a new one.", 409);
      await openTab();
      fireEvent.click(await screen.findByRole("button", { name: "Resend invitation to ben@acme.io" }));
      expect(await screen.findByRole("alert")).toHaveTextContent("That invitation can no longer be resent. Send a new one.");
      expect(screen.getByRole("rowheader", { name: "ben@acme.io" })).toBeInTheDocument();
    });

    it("revokes only after a confirmation, and the row goes", async () => {
      await openTab();
      fireEvent.click(await screen.findByRole("button", { name: "Revoke invitation to ann@acme.io" }));
      expect(writes().filter(([path]) => String(path).startsWith("/org/invitations/"))).toEqual([]);
      list = list.filter((item) => item.id !== "inv_1");
      fireEvent.click(screen.getByRole("button", { name: "Revoke invitation" }));
      await waitFor(() => expect(screen.queryByRole("rowheader", { name: "ann@acme.io" })).toBeNull());
      expect(apiRequest).toHaveBeenCalledWith("/org/invitations/inv_1", { method: "DELETE" });
      expect(screen.getByText("The invitation to ann@acme.io was revoked.")).toBeInTheDocument();
    });

    it("can back out of a revoke", async () => {
      await openTab();
      fireEvent.click(await screen.findByRole("button", { name: "Revoke invitation to ann@acme.io" }));
      fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
      expect(screen.getByRole("button", { name: "Revoke invitation to ann@acme.io" })).toBeInTheDocument();
      expect(writes()).toEqual([]);
    });

    it("shows why the list cannot be loaded, while the form still works", async () => {
      apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
        if (path === "/org/members") return PEOPLE;
        if (path === "/org/model") return MODEL;
        if (path === "/org/groups/overview") return [];
        if (path === "/org/invitations" && !init) throw new ApiError("Invitations need WorkOS authentication.", 503);
        return undefined;
      });
      await openTab();
      expect(await screen.findByRole("alert")).toHaveTextContent("Invitations need WorkOS authentication.");
      expect(screen.getByLabelText("Email address 1")).toBeInTheDocument();
    });
  });

  it("cannot send without roles, and says why", async () => {
    apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path === "/org/members") return PEOPLE;
      if (path === "/org/model") throw new ApiError("The access model needs WorkOS authentication.", 503);
      if (path === "/org/groups/overview") return [];
      if (path === "/org/invitations" && !init) return [];
      return undefined;
    });
    await openTab();
    expect(screen.getByText("The roles could not be loaded, so invitations cannot be sent yet.")).toBeInTheDocument();
    type(1, "a@x.io");
    expect(sendButton()).toBeDisabled();
  });
});
