import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { WorkspaceUserProvider } from "@/hooks/use-workspace-user";
import { ApiError } from "@/lib/api";

import OrganizationCreatePage from "./organization-create-page";

const apiRequest = vi.fn();
const push = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }), usePathname: () => "/app/organizations/new" }));

let failure: Record<string, Error>;
let accounts: Record<string, string>;
let addResults: Array<{ email: string; role: string; status: string; detail: string }> | null = null;
let results: Array<{ email: string; role: string; status: string; detail: string; invitation_id: string | null }> | null;

beforeEach(() => {
  apiRequest.mockReset();
  push.mockReset();
  failure = {};
  results = null;
  addResults = null;
  accounts = { "ann@elsewhere.io": "Ann Else", "ben@elsewhere.io": "Ben Else" };
  apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${path}`;
    if (failure[key]) throw failure[key];
    if (key === "POST /platform/accounts/lookup") {
      const email = JSON.parse(String(init?.body)).email as string;
      if (!(email in accounts)) throw new ApiError("No account for that address. Invite them by email instead.", 404);
      return { email, name: accounts[email] };
    }
    if (key === "POST /platform/organizations/org_new1/members") {
      const sent = JSON.parse(String(init?.body)).members as Array<{ email: string; role: string }>;
      const out = addResults ?? sent.map((item) => ({ ...item, status: "added", detail: "Added." }));
      return { results: out, added: out.filter((r) => r.status === "added").length };
    }
    if (key === "POST /platform/organizations") return { tenant_id: "org_new1", name: JSON.parse(String(init?.body)).name.trim().replace(/\s+/g, " ") };
    if (key === "POST /platform/organizations/org_new1/invitations") {
      const sent = JSON.parse(String(init?.body)).invitations as Array<{ email: string; role: string }>;
      const out = results ?? sent.map((item) => ({ ...item, status: "sent", detail: "Invitation sent.", invitation_id: "invitation_1" }));
      return { sent: out.filter((r) => r.status === "sent").length, results: out };
    }
    throw new Error(`unexpected ${key}`);
  });
});
afterEach(cleanup);

function open(platform = true) {
  const user = { workos_id: "u1", tenant_id: "org_platform", role: "member", platform: platform ? { role: "supervisor", permissions: [] } : null };
  return render(<WorkspaceUserProvider user={user}><OrganizationCreatePage /></WorkspaceUserProvider>);
}
const bodyOf = (method: string, path: string) => {
  const call = apiRequest.mock.calls.find(([p, init]) => p === path && ((init as RequestInit | undefined)?.method ?? "GET") === method);
  return call ? JSON.parse(String((call[1] as RequestInit).body)) : undefined;
};
const name = (value: string) => fireEvent.change(screen.getByLabelText("Name"), { target: { value } });
const addDomain = (value: string) => { fireEvent.change(screen.getByLabelText("Domains"), { target: { value } }); fireEvent.click(screen.getByRole("button", { name: "Add domain" })); };
const useExisting = () => fireEvent.click(screen.getByRole("button", { name: "Add existing account" }));
const addPerson = (value: string, role = "member") => {
  fireEvent.change(screen.getByLabelText("Role for the person being added"), { target: { value: role } });
  fireEvent.change(screen.getByLabelText(/^Email (address|of the existing account)/), { target: { value } });
  fireEvent.click(screen.getByRole("button", { name: "Add" }));
};
const create = () => fireEvent.click(screen.getByRole("button", { name: "Create organization" }));

describe("Create organization", () => {
  it("is for the platform supervisor only, and asks nothing of anyone else", () => {
    open(false);
    expect(screen.getByRole("alert")).toHaveTextContent("Only the platform supervisor can create organizations");
    expect(apiRequest).not.toHaveBeenCalled();
  });

  it("shows the page: details, people and a summary, with a way back to the list", () => {
    open();
    expect(screen.getByRole("heading", { name: "Create organization", level: 1 })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Organizations" })).toHaveAttribute("href", "/app/organizations");
    const summary = screen.getByRole("complementary", { name: "Summary" });
    expect(within(summary).getByText("Platform defaults")).toBeInTheDocument();
    expect(within(summary).getByText("None yet")).toBeInTheDocument();
    expect(within(summary).getByRole("link", { name: "Cancel" })).toHaveAttribute("href", "/app/organizations");
    expect(screen.getByRole("button", { name: "Create organization" })).toBeDisabled();
  });

  it("keeps the summary in step with what is typed", () => {
    open();
    name("  Acme   Ltd ");
    addDomain("Acme.com");
    addPerson("maria@acme.com", "admin");
    const summary = screen.getByRole("complementary", { name: "Summary" });
    expect(within(summary).getByText("Acme Ltd")).toBeInTheDocument();
    expect(within(summary).getByText("acme.com")).toBeInTheDocument();
    expect(within(summary).getByText("1 to invite")).toBeInTheDocument();
  });

  it("creates it with only a name, and opens it", async () => {
    open();
    name("New Customer");
    create();
    await waitFor(() => expect(push).toHaveBeenCalledWith("/app/organizations?org=org_new1&created=1"));
    expect(bodyOf("POST", "/platform/organizations")).toEqual({ name: "New Customer" });
    expect(bodyOf("POST", "/platform/organizations/org_new1/invitations")).toBeUndefined();
  });

  it("sends the domains it was given, once each, cleaned", async () => {
    open();
    name("New Customer");
    addDomain(" Acme.IO ");
    addDomain("acme.io");
    expect(screen.getByRole("alert")).toHaveTextContent("already in the list");
    addDomain("acme.co.uk");
    create();
    await waitFor(() => expect(push).toHaveBeenCalled());
    expect(bodyOf("POST", "/platform/organizations")).toEqual({ name: "New Customer", domains: ["acme.io", "acme.co.uk"] });
  });

  it.each(["acme", "https://acme.io", "ann@acme.io", "gmail.com"])("will not add the domain %s", (bad) => {
    open();
    addDomain(bad);
    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Added domains" })).toBeNull();
  });

  it("removes a domain from the list", () => {
    open();
    addDomain("acme.com");
    fireEvent.click(screen.getByRole("button", { name: "Remove acme.com" }));
    expect(screen.queryByRole("list", { name: "Added domains" })).toBeNull();
  });

  it("will not create with a name that is too short", () => {
    open();
    name("x");
    expect(screen.getByRole("alert")).toHaveTextContent("The name needs at least 2 characters.");
    expect(screen.getByRole("button", { name: "Create organization" })).toBeDisabled();
  });

  it("invites each person with the role chosen for them once the organization exists", async () => {
    open();
    name("New Customer");
    addPerson("Maria@Acme.com", "admin");
    addPerson("dev@acme.com");
    fireEvent.change(screen.getByLabelText("Role of dev@acme.com"), { target: { value: "admin" } });
    fireEvent.change(screen.getByLabelText("Role of dev@acme.com"), { target: { value: "member" } });
    create();
    await waitFor(() => expect(push).toHaveBeenCalledWith("/app/organizations?org=org_new1&created=1"));
    expect(bodyOf("POST", "/platform/organizations/org_new1/invitations")).toEqual({ invitations: [{ email: "maria@acme.com", role: "admin" }, { email: "dev@acme.com", role: "member" }] });
  });

  it("adds several pasted addresses, skips repeats and keeps the ones that are not addresses to fix", () => {
    open();
    addPerson("a@x.io, b@x.io, a@x.io, nonsense");
    const list = screen.getByRole("list", { name: "People to add" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(2);
    expect(screen.getByRole("alert")).toHaveTextContent("Not a valid address: nonsense");
    expect(screen.getByLabelText(/^Email (address|of the existing account)/)).toHaveValue("nonsense");
  });

  it("removes a person from the list", () => {
    open();
    addPerson("a@x.io");
    fireEvent.click(screen.getByRole("button", { name: "Remove a@x.io" }));
    expect(screen.queryByRole("list", { name: "People to add" })).toBeNull();
  });

  it("says when nobody is invited, and when nobody is an administrator", () => {
    open();
    expect(screen.getByText(/nobody can sign in to this organization/)).toBeInTheDocument();
    addPerson("a@x.io");
    expect(screen.getByRole("note")).toHaveTextContent("No one is added as an administrator");
    fireEvent.change(screen.getByLabelText("Role of a@x.io"), { target: { value: "admin" } });
    expect(screen.queryByRole("note")).toBeNull();
  });

  it("shows the server's own words when the name is taken, and creates nothing else", async () => {
    failure["POST /platform/organizations"] = new ApiError("An organization with that name already exists.", 409);
    open();
    name("Acme Ltd");
    addPerson("a@x.io");
    create();
    expect(await screen.findByText("An organization with that name already exists.")).toBeInTheDocument();
    expect(push).not.toHaveBeenCalled();
    expect(bodyOf("POST", "/platform/organizations/org_new1/invitations")).toBeUndefined();
    expect(screen.getByLabelText("Name")).toHaveValue("Acme Ltd");
  });

  it("when some invitations fail, says the organization exists, shows each result and does not create it again", async () => {
    results = [
      { email: "a@x.io", role: "member", status: "sent", detail: "Invitation sent.", invitation_id: "i1" },
      { email: "b@x.io", role: "member", status: "failed", detail: "Could not send.", invitation_id: null }
    ];
    open();
    name("New Customer");
    addPerson("a@x.io, b@x.io");
    create();
    expect(await screen.findByRole("heading", { name: "New Customer was created" })).toBeInTheDocument();
    expect(screen.getByRole("status", { name: "Invitation results" })).toHaveTextContent("b@x.io");
    expect(push).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Open New Customer" }));
    expect(push).toHaveBeenCalledWith("/app/organizations?org=org_new1&created=1");
    expect(apiRequest.mock.calls.filter(([p, init]) => p === "/platform/organizations" && (init as RequestInit).method === "POST")).toHaveLength(1);
  });

  it("when the invitations as a whole fail, the organization still exists and the reason is shown", async () => {
    failure["POST /platform/organizations/org_new1/invitations"] = new ApiError("Invitations are temporarily unavailable. Try again shortly.", 503);
    open();
    name("New Customer");
    addPerson("a@x.io");
    create();
    expect(await screen.findByRole("heading", { name: "New Customer was created" })).toBeInTheDocument();
    expect(screen.getByText("Invitations are temporarily unavailable. Try again shortly.")).toBeInTheDocument();
    expect(push).not.toHaveBeenCalled();
  });

  it("offers the two ways to add people, inviting by default", () => {
    open();
    expect(screen.getByRole("button", { name: "Invite by email", pressed: true })).toBeInTheDocument();
    useExisting();
    expect(screen.getByRole("button", { name: "Add existing account", pressed: true })).toBeInTheDocument();
    expect(screen.getByLabelText("Email of the existing account")).toBeInTheDocument();
  });

  it("looks an existing account up and shows the person it found, so a typo is caught before anything is created", async () => {
    open();
    useExisting();
    addPerson("Ann@Elsewhere.io", "admin");
    const list = await screen.findByRole("list", { name: "People to add" });
    expect(within(list).getByText("ann@elsewhere.io")).toBeInTheDocument();
    expect(within(list).getByText(/Existing account · Ann Else/)).toBeInTheDocument();
    expect(bodyOf("POST", "/platform/accounts/lookup")).toEqual({ email: "ann@elsewhere.io" });
    expect(apiRequest.mock.calls.some(([p]) => String(p).endsWith("/members"))).toBe(false);
  });

  it("refuses an address with no account, says to invite instead, and keeps it in the box", async () => {
    open();
    useExisting();
    addPerson("nobody@x.io");
    expect(await screen.findByText(/nobody@x\.io: No account for that address\. Invite them by email instead\./)).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "People to add" })).toBeNull();
    expect(screen.getByLabelText("Email of the existing account")).toHaveValue("nobody@x.io");
  });

  it("adds the existing accounts straight in and invites the others, each with its role", async () => {
    open();
    useExisting();
    addPerson("ann@elsewhere.io", "admin");
    await screen.findByRole("list", { name: "People to add" });
    fireEvent.click(screen.getByRole("button", { name: "Invite by email" }));
    addPerson("new@acme.io");
    await waitFor(() => expect(within(screen.getByRole("list", { name: "People to add" })).getAllByRole("listitem")).toHaveLength(2));
    expect(within(screen.getByRole("complementary", { name: "Summary" })).getByText("1 to invite · 1 to add")).toBeInTheDocument();
    name("New Customer");
    create();
    await waitFor(() => expect(push).toHaveBeenCalledWith("/app/organizations?org=org_new1&created=1"));
    expect(bodyOf("POST", "/platform/organizations/org_new1/members")).toEqual({ members: [{ email: "ann@elsewhere.io", role: "admin" }] });
    expect(bodyOf("POST", "/platform/organizations/org_new1/invitations")).toEqual({ invitations: [{ email: "new@acme.io", role: "member" }] });
  });

  it("with only existing accounts it sends no invitations", async () => {
    open();
    useExisting();
    addPerson("ann@elsewhere.io");
    await screen.findByRole("list", { name: "People to add" });
    name("New Customer");
    create();
    await waitFor(() => expect(push).toHaveBeenCalled());
    expect(bodyOf("POST", "/platform/organizations/org_new1/invitations")).toBeUndefined();
  });

  it("when an account cannot be added, keeps the organization and shows every result", async () => {
    addResults = [{ email: "ann@elsewhere.io", role: "member", status: "already_member", detail: "Already has a membership in this organization." }];
    open();
    useExisting();
    addPerson("ann@elsewhere.io");
    await screen.findByRole("list", { name: "People to add" });
    name("New Customer");
    create();
    expect(await screen.findByRole("heading", { name: "New Customer was created" })).toBeInTheDocument();
    expect(screen.getByRole("status", { name: "Invitation results" })).toHaveTextContent("Already has a membership in this organization.");
    expect(screen.getByText("0 of 1 person added or invited")).toBeInTheDocument();
    expect(push).not.toHaveBeenCalled();
  });
});
