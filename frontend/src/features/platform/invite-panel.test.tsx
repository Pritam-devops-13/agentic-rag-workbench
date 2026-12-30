import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { InviteResults } from "@/features/access/invite-results";
import { ApiError } from "@/lib/api";

import { InvitePanel } from "./invite-panel";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const ACME = { tenant_id: "org_acme", name: "Acme Ltd" };
const posts = () => apiRequest.mock.calls.map(([path, init]) => ({ path: String(path), body: JSON.parse(String((init as RequestInit).body)) }));
const answer = (emails: string[], role: string) => ({ sent: emails.length, results: emails.map((email) => ({ email, role, status: "sent", detail: "Invitation sent.", invitation_id: `invitation_${email}` })) });

beforeEach(() => {
  apiRequest.mockReset();
  apiRequest.mockImplementation(async (_path: string, init: RequestInit) => { const b = JSON.parse(String(init.body)); return answer(b.invitations.map((i: { email: string }) => i.email), b.invitations[0].role); });
});
afterEach(cleanup);

describe("Invite people (supervisor)", () => {
  it("invites to the organization being looked at, and there is nothing else to choose", async () => {
    render(<InvitePanel organization={ACME} />);
    expect(screen.queryByLabelText("Organization")).toBeNull();
    expect(screen.queryByLabelText("Organization id")).toBeNull(); // an organization has to exist: its id is never typed
    fireEvent.change(screen.getByLabelText("E-mail addresses"), { target: { value: "ann@x.io, ben@x.io" } });
    expect(screen.getByText("2 people to Acme Ltd")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Send invitations" }));

    expect(await screen.findByLabelText("Invitation results")).toBeInTheDocument();
    expect(posts()).toEqual([{ path: "/platform/organizations/org_acme/invitations", body: { invitations: [{ email: "ann@x.io", role: "member" }, { email: "ben@x.io", role: "member" }] } }]);
    expect(screen.getByLabelText("E-mail addresses")).toHaveValue(""); // the addresses are cleared once sent
  });

  it("sends the chosen role, and warns about an administrator", async () => {
    render(<InvitePanel organization={ACME} />);
    fireEvent.change(screen.getByLabelText("E-mail addresses"), { target: { value: "founder@new.io" } });
    fireEvent.change(screen.getByLabelText("Role in the organization"), { target: { value: "admin" } });
    expect(screen.getByRole("note")).toHaveTextContent("An administrator manages people, workspaces and access in that organization.");
    fireEvent.click(screen.getByRole("button", { name: "Send invitations" }));

    await waitFor(() => expect(posts()[0].body).toEqual({ invitations: [{ email: "founder@new.io", role: "admin" }] }));
  });

  it("names an organization by its name, and says so when it has none", () => {
    render(<InvitePanel organization={{ tenant_id: "org_x", name: null }} />);
    fireEvent.change(screen.getByLabelText("E-mail addresses"), { target: { value: "a@x.io" } });
    expect(screen.getByText("1 person to Unnamed organization")).toBeInTheDocument();
    expect(screen.queryByText(/org_x/)).toBeNull(); // never the id
  });

  it("will not send with no address or with too many", () => {
    render(<InvitePanel organization={ACME} />);
    expect(screen.getByRole("button", { name: "Send invitations" })).toBeDisabled();
    fireEvent.change(screen.getByLabelText("E-mail addresses"), { target: { value: Array.from({ length: 51 }, (_, n) => `p${n}@x.io`).join(", ") } });
    expect(screen.getByRole("alert")).toHaveTextContent("Invite at most 50 people at a time.");
    expect(screen.getByRole("button", { name: "Send invitations" })).toBeDisabled();
    expect(apiRequest).not.toHaveBeenCalled();
  });

  it("shows the server's own words when the whole request is refused, and keeps the addresses", async () => {
    apiRequest.mockImplementation(async () => { throw new ApiError("No such organization.", 404); });
    render(<InvitePanel organization={ACME} />);
    fireEvent.change(screen.getByLabelText("E-mail addresses"), { target: { value: "ann@x.io" } });
    fireEvent.click(screen.getByRole("button", { name: "Send invitations" }));

    expect(await screen.findByText("No such organization.")).toBeInTheDocument();
    expect(screen.getByLabelText("E-mail addresses")).toHaveValue("ann@x.io");
  });

  it("keeps only the addresses that were not sent, and tells the page so it can refresh", async () => {
    const onSent = vi.fn();
    apiRequest.mockImplementation(async () => ({ sent: 1, results: [
      { email: "ann@x.io", role: "member", status: "sent", detail: "Invitation sent.", invitation_id: "invitation_1" },
      { email: "ben@x.io", role: "member", status: "failed", detail: "The invitation could not be sent. Check the address and try again.", invitation_id: null }
    ] }));
    render(<InvitePanel organization={ACME} onSent={onSent} />);
    fireEvent.change(screen.getByLabelText("E-mail addresses"), { target: { value: "ann@x.io, ben@x.io" } });
    fireEvent.click(screen.getByRole("button", { name: "Send invitations" }));

    expect(await screen.findByText("1 of 2 invitations sent")).toBeInTheDocument();
    expect(screen.getByLabelText("E-mail addresses")).toHaveValue("ben@x.io");
    expect(onSent).toHaveBeenCalledTimes(1);
  });

  it("explains that organization administrators can only invite people who already have an account", () => {
    render(<InvitePanel organization={ACME} />);
    expect(screen.getByText(/can only invite people who already have an account/)).toBeInTheDocument();
  });
});

describe("Invitation results", () => {
  it("shows an address an administrator cannot invite as 'No account yet', with the server's detail", () => {
    render(<InviteResults response={{ sent: 0, results: [{ email: "new@x.io", role: "member", status: "no_account", detail: "This person has no account yet. Ask the platform supervisor to invite them.", invitation_id: null }] }} onDismiss={() => undefined} />);
    expect(screen.getByText("No account yet")).toBeInTheDocument();
    expect(screen.getByText(/Ask the platform supervisor to invite them/)).toBeInTheDocument();
  });
});
