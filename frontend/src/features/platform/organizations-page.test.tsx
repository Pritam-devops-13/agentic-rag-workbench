import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { WorkspaceUserProvider } from "@/hooks/use-workspace-user";
import { ApiError } from "@/lib/api";
import type { Member, OrganizationItem, PendingInvitation } from "@/lib/organizations";

import OrganizationsPage from "./organizations-page";

// The address: a tiny stand-in for the router that keeps the query string and tells the page when it changes.
const nav = vi.hoisted(() => {
  let search = "";
  const listeners = new Set<() => void>();
  return {
    get: () => search,
    set: (value: string) => { search = value; listeners.forEach((listener) => listener()); },
    subscribe: (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener); }; }
  };
});
vi.mock("next/navigation", async () => {
  const React = await import("react");
  return {
    usePathname: () => "/app/organizations",
    useRouter: () => ({ push: (url: string) => nav.set(url.split("?")[1] ?? "") }),
    useSearchParams: () => {
      const search = React.useSyncExternalStore(nav.subscribe, nav.get, nav.get);
      return React.useMemo(() => new URLSearchParams(search), [search]);
    }
  };
});

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const person = (user_id: string, name: string, role: string): Member => ({ user_id, name, email: `${name.split(" ")[0].toLowerCase()}@acme.io`, role });
const LIMITS = { tenant_id: "org_acme", name: "Acme Ltd", limits: { monthly_budget_usd: null, budget_mode: "hard", tokens_per_minute: null, allowed_models: null }, status: { spent_usd: 0, percent: null, state: "none" }, shares: [], allocated_usd: 0, over_allocated: false, available_models: ["haiku", "luna"], platform_default_models: null, effective_models: null, updated_at: null, updated_by: "", audit: [] };

let limitsOverride: Record<string, unknown>;
let older: Array<Record<string, unknown>>;
let orgs: OrganizationItem[];
let members: Member[];
let invitations: PendingInvitation[];
let failure: Record<string, Error>;

function serve() {
  apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const key = `${method} ${path}`;
    if (failure[key]) throw failure[key];
    if (key === "GET /platform/organizations") return orgs;
    if (method === "GET" && path.startsWith("/platform/organizations/org_acme/limits/audit")) return older;
    if (method === "POST" && path === "/platform/organizations/org_acme/members") {
      const sent = JSON.parse(String(init?.body)).members as Array<{ email: string; role: string }>;
      return { added: sent.length, results: sent.map((item) => ({ ...item, status: "added", detail: "Added." })) };
    }
    const detail = path.match(/^\/platform\/organizations\/([^/]+)\/(members|invitations|limits)(?:\/([^/]+))?$/);
    if (detail) {
      if (method === "GET" && detail[2] === "members") return members;
      if (method === "GET" && detail[2] === "invitations") return invitations;
      if (method === "GET" && detail[2] === "limits") return { ...LIMITS, ...limitsOverride, tenant_id: detail[1] };
      if (method === "DELETE" && detail[2] === "members") { members = members.filter((m) => m.user_id !== detail[3]); return undefined; }
    }
    throw new Error(`unexpected ${key}`);
  });
}

function open(platform = true, search = "") {
  nav.set(search.replace(/^\?/, ""));
  const user = { workos_id: "u1", tenant_id: "org_platform", role: "member", platform: platform ? { role: "supervisor", permissions: [] } : null };
  return render(<WorkspaceUserProvider user={user}><OrganizationsPage /></WorkspaceUserProvider>);
}
const called = (method: string, path: string) => apiRequest.mock.calls.find(([p, init]) => p === path && ((init as RequestInit | undefined)?.method ?? "GET") === method);
const row = async (name: string) => within((await screen.findByRole("button", { name: `Open ${name}` })).closest("tr") as HTMLElement);
const openOrg = async (name: string) => { fireEvent.click(await screen.findByRole("button", { name: `Open ${name}` })); return screen.findByRole("heading", { name, level: 1 }); };

beforeEach(() => {
  apiRequest.mockReset();
  orgs = [{ tenant_id: "org_acme", name: "Acme Ltd" }, { tenant_id: "org_beta", name: "Beta Co" }];
  members = [person("u_ann", "Ann Admin", "admin"), person("u_bob", "Bob Boss", "admin"), person("u_zoe", "Zoe Zed", "member")];
  invitations = [{ id: "invitation_1", email: "new@acme.io", role: "admin", state: "pending", expires_at: "2026-12-01", created_at: "2026-11-05" }, { id: "invitation_2", email: "late@acme.io", role: null, state: "expired", expires_at: "2026-10-01", created_at: "2026-09-20" }];
  failure = {};
  limitsOverride = {};
  older = [];
  serve();
});
afterEach(cleanup);

describe("Organizations (supervisor)", () => {
  it("asks nothing and says so for anyone who is not the supervisor", () => {
    open(false);
    expect(screen.getByRole("alert")).toHaveTextContent("Only the platform supervisor can manage organizations");
    expect(apiRequest).not.toHaveBeenCalled();
  });

  it("lists the organizations by name and never by their WorkOS id", async () => {
    open();
    const list = await screen.findByRole("table", { name: "Organizations" });
    expect(within(list).getByRole("button", { name: "Open Acme Ltd" })).toBeInTheDocument();
    expect(within(list).getByRole("button", { name: "Open Beta Co" })).toBeInTheDocument();
    expect(screen.queryByText("org_acme")).toBeNull();
  });

  it("calls an organization with no name unnamed, not by its id", async () => {
    orgs = [{ tenant_id: "org_x", name: null }];
    serve();
    open();
    expect(await screen.findByRole("button", { name: "Open Unnamed organization" })).toBeInTheDocument();
    expect(screen.queryByText("org_x")).toBeNull();
  });

  it("links to the page that creates an organization", async () => {
    open();
    expect(await screen.findByRole("link", { name: /New organization/ })).toHaveAttribute("href", "/app/organizations/new");
  });

  it("opens an organization just created with a welcome that says what to do next", async () => {
    open(true, "?org=org_acme&created=1");
    expect(await screen.findByRole("heading", { name: "Acme Ltd", level: 1 })).toBeInTheDocument();
    expect(screen.getByText(/Acme Ltd was created\. Set its models and limits/)).toBeInTheDocument();
  });

  it("leads to the default models page, which is not part of this list", async () => {
    open();
    expect(await screen.findByRole("link", { name: "Default models" })).toHaveAttribute("href", "/app/organizations/defaults");
    expect(screen.queryByRole("heading", { name: "Default models" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Default model access" })).toBeNull();
  });

  it("shows each domain with whether it is verified, and the date it was created", async () => {
    orgs = [
      { tenant_id: "org_acme", name: "Acme Ltd", created_at: "2026-11-04T10:00:00.000Z", domains: [{ domain: "acme.com", state: "pending" }] },
      { tenant_id: "org_glo", name: "Globex Corp", domains: [{ domain: "globex.io", state: "verified" }, { domain: "globex.com", state: "pending" }] },
      { tenant_id: "org_ini", name: "Initech" }
    ];
    serve();
    open();
    const acme = await row("Acme Ltd");
    expect(acme.getByText("acme.com")).toBeInTheDocument();
    expect(acme.getByText("Pending")).toBeInTheDocument();
    expect(acme.getByText("Created 4 Nov 2026")).toBeInTheDocument();
    const globex = await row("Globex Corp");
    expect(globex.getByText("Verified")).toBeInTheDocument();
    expect(globex.getByText("+1 more")).toBeInTheDocument();
    expect((await row("Initech")).getByText("No domain")).toBeInTheDocument();
  });

  it("offers to invite people to an organization that has none, and opens it", async () => {
    orgs = [{ tenant_id: "org_acme", name: "Acme Ltd", members: 0, admins: 0 }];
    serve();
    open();
    fireEvent.click((await row("Acme Ltd")).getByRole("button", { name: "Invite people" }));
    expect(await screen.findByRole("heading", { name: "Acme Ltd", level: 1 })).toBeInTheDocument();
  });

  it("opens an organization from its Manage button", async () => {
    open();
    fireEvent.click(await screen.findByRole("button", { name: "Manage Beta Co" }));
    expect(await screen.findByRole("heading", { name: "Beta Co", level: 1 })).toBeInTheDocument();
  });

  it("counts the organizations, and how many match a search", async () => {
    open();
    expect(await screen.findByText("2 organizations")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Search organizations"), { target: { value: "beta" } });
    expect(screen.getByText("1 of 2")).toBeInTheDocument();
  });

  it("reports a failure to load the list", async () => {
    failure["GET /platform/organizations"] = new Error("Organizations are temporarily unavailable. Try again shortly.");
    open();
    expect(await screen.findByText("Organizations are temporarily unavailable. Try again shortly.")).toBeInTheDocument();
  });

  it("searches the list by name", async () => {
    orgs = Array.from({ length: 7 }, (_, n) => ({ tenant_id: `org_${n}`, name: `Customer ${n}` }));
    serve();
    open();
    fireEvent.change(await screen.findByLabelText("Search organizations"), { target: { value: "customer 3" } });
    const list = screen.getByRole("table", { name: "Organizations" });
    expect(within(list).getAllByRole("button", { name: /^Open / })).toHaveLength(1);
    expect(within(list).getByRole("button", { name: "Open Customer 3" })).toBeInTheDocument();
  });
});

describe("Organizations: the list's columns", () => {
  it("shows how many people each organization has, and no more than that", async () => {
    orgs = [{ tenant_id: "org_acme", name: "Acme Ltd", members: 3, admins: 2 }, { tenant_id: "org_beta", name: "Beta Co", members: 1, admins: 1 }, { tenant_id: "org_gone", name: "Gone Inc", members: null, admins: null }];
    serve();
    open();
    const acme = await row("Acme Ltd");
    expect(acme.getByText(/3 people/)).toBeInTheDocument();
    expect(acme.queryByText(/administrator/)).toBeNull(); // the count of administrators is on the organization's own page
    const beta = await row("Beta Co");
    expect(beta.getByText(/1 person/)).toBeInTheDocument();
    expect(beta.queryByText(/administrator/)).toBeNull();
    expect((await row("Gone Inc")).getAllByText("—").length).toBeGreaterThan(0);
  });

  it("has no model column: models are chosen on an organization's own page and under Default models", async () => {
    orgs = [{ tenant_id: "org_acme", name: "Acme Ltd", models: ["haiku", "luna"], models_from: "own" }];
    serve();
    open();
    const acme = await row("Acme Ltd");
    const table = acme ? screen.getByRole("table", { name: "Organizations" }) : null;
    expect(within(table as HTMLElement).getAllByRole("columnheader").map((cell) => cell.textContent)).toEqual(["Organization", "Domain", "People", "Budget this month", "Actions"]);
    expect(screen.queryByText(/models? for Acme Ltd/)).toBeNull();
    expect(screen.queryByText("Custom selection")).toBeNull();
    expect(screen.queryByText("Platform default")).toBeNull();
    expect(called("GET", "/platform/limits/defaults")).toBeUndefined(); // and nothing is fetched to label them
  });

  it("opens the tab named in the address, and the Members tab for anything else", async () => {
    open(true, "?org=org_acme&tab=changes");
    expect(await screen.findByRole("tab", { name: "Changes", selected: true })).toBeInTheDocument();
    cleanup();
    open(true, "?org=org_acme&tab=nonsense");
    expect(await screen.findByRole("tab", { name: /^Members/, selected: true })).toBeInTheDocument();
  });

  it("shows the budget and its state, or that none is set", async () => {
    orgs = [
      { tenant_id: "org_acme", name: "Acme Ltd", spent_usd: 85, budget: { monthly_budget_usd: 100, mode: "soft", spent_usd: 85, percent: 85, state: "warning" } },
      { tenant_id: "org_beta", name: "Beta Co", spent_usd: 3 }
    ];
    serve();
    open();
    const acme = await row("Acme Ltd");
    expect(acme.getByText(/\$85\.00 of \$100\.00 \(85%\)/)).toBeInTheDocument();
    expect(acme.getByText("Over 80%")).toBeInTheDocument();
    const beta = await row("Beta Co");
    expect(beta.getByText(/\$3\.00 spent/)).toBeInTheDocument();
    expect(beta.getByText("no budget set")).toBeInTheDocument();
  });

  it("still lists an organization from an API that sends only names", async () => {
    open();
    const acme = await row("Acme Ltd");
    expect(acme.getByText("no budget set")).toBeInTheDocument();
  });
});

describe("Organizations: one organization", () => {
  it("shows its people by name, e-mail address and role", async () => {
    open();
    await openOrg("Acme Ltd");
    const table = await screen.findByRole("table", { name: "The people of Acme Ltd" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows.map((row) => within(row).getAllByRole("cell").slice(0, 2).map((cell) => cell.textContent).join("|"))).toEqual(["ann@acme.io|Administrator", "bob@acme.io|Administrator", "zoe@acme.io|Member"]);
  });

  it("removes a person only after a second click, and says so", async () => {
    open();
    await openOrg("Acme Ltd");
    fireEvent.click(await screen.findByRole("button", { name: "Remove Zoe Zed" }));
    expect(called("DELETE", "/platform/organizations/org_acme/members/u_zoe")).toBeUndefined(); // not yet: it asks first
    const asking = screen.getByRole("group", { name: "Remove Zoe Zed?" });
    fireEvent.click(within(asking).getByRole("button", { name: "Remove" }));

    expect(await screen.findByText("Zoe Zed was removed from Acme Ltd.")).toBeInTheDocument();
    expect(called("DELETE", "/platform/organizations/org_acme/members/u_zoe")).toBeDefined();
    await waitFor(() => expect(screen.queryByText("zoe@acme.io")).toBeNull());
  });

  it("can be cancelled", async () => {
    open();
    await openOrg("Acme Ltd");
    fireEvent.click(await screen.findByRole("button", { name: "Remove Zoe Zed" }));
    fireEvent.click(within(screen.getByRole("group", { name: "Remove Zoe Zed?" })).getByRole("button", { name: "Cancel" }));
    expect(screen.getByRole("button", { name: "Remove Zoe Zed" })).toBeInTheDocument();
    expect(called("DELETE", "/platform/organizations/org_acme/members/u_zoe")).toBeUndefined();
  });

  it("does not offer to remove the last administrator", async () => {
    members = [person("u_ann", "Ann Admin", "admin"), person("u_zoe", "Zoe Zed", "member")];
    serve();
    open();
    await openOrg("Acme Ltd");
    const button = await screen.findByRole("button", { name: "Remove Ann Admin" });
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute("title", "The organization must keep at least one administrator.");
    expect(screen.getByRole("button", { name: "Remove Zoe Zed" })).toBeEnabled();
  });

  it("shows the server's own words if a removal is refused", async () => {
    failure["DELETE /platform/organizations/org_acme/members/u_zoe"] = new ApiError("That person is not a member of this organization.", 404);
    open();
    await openOrg("Acme Ltd");
    fireEvent.click(await screen.findByRole("button", { name: "Remove Zoe Zed" }));
    fireEvent.click(within(screen.getByRole("group", { name: "Remove Zoe Zed?" })).getByRole("button", { name: "Remove" }));
    expect(await screen.findByText("That person is not a member of this organization.")).toBeInTheDocument();
  });

  it("says plainly when nobody is in it yet", async () => {
    members = [];
    serve();
    open();
    await openOrg("Beta Co");
    expect(await screen.findByText(/No one is in this organization yet\. Add its first administrator on the right\./)).toBeInTheDocument();
  });

  it("lists who was invited and has not joined, with the role they were sent with", async () => {
    open();
    await openOrg("Acme Ltd");
    fireEvent.click(await screen.findByRole("tab", { name: "Invitations (1)" }));
    const table = await screen.findByRole("table", { name: "Open invitations to Acme Ltd" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows.map((row) => within(row).getAllByRole("cell").map((cell) => cell.textContent).join("|"))).toEqual(["Administrator|Waiting to accept|1 Dec 2026", "Role not recorded|Expired|1 Oct 2026"]);
    expect(within(table).getByRole("rowheader", { name: "new@acme.io" })).toBeInTheDocument();
  });

  it("says plainly when no invitation is waiting", async () => {
    invitations = [];
    serve();
    open();
    await openOrg("Acme Ltd");
    fireEvent.click(await screen.findByRole("tab", { name: "Invitations (0)" }));
    expect(await screen.findByText("No invitation is waiting.")).toBeInTheDocument();
  });

  it("invites to this organization, then refreshes who is invited and the count", async () => {
    const base = apiRequest.getMockImplementation() as (path: string, init?: RequestInit) => Promise<unknown>; // the standard answers, plus a sending
    apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path.endsWith("/invitations") && init?.method === "POST") { invitations = [...invitations, { id: "invitation_9", email: "ann@x.io", role: "member", state: "pending", expires_at: "2026-12-01", created_at: "2026-11-06" }]; return { sent: 1, results: [{ email: "ann@x.io", role: "member", status: "sent", detail: "Invitation sent.", invitation_id: "invitation_9" }] }; }
      return base(path, init);
    });
    open();
    await openOrg("Acme Ltd");
    fireEvent.change(await screen.findByLabelText("E-mail addresses"), { target: { value: "ann@x.io" } });
    fireEvent.click(screen.getByRole("button", { name: "Send invitations" }));

    expect(await screen.findByText("1 of 1 invitation sent")).toBeInTheDocument();
    fireEvent.click(await screen.findByRole("tab", { name: "Invitations (2)" }));
    const table = await screen.findByRole("table", { name: "Open invitations to Acme Ltd" });
    await waitFor(() => expect(within(table).getByText("ann@x.io")).toBeInTheDocument());
    expect(called("POST", "/platform/organizations/org_acme/invitations")).toBeDefined();
  });

  it("adds an existing account straight in, with its role, and refreshes the people", async () => {
    open();
    await openOrg("Acme Ltd");
    fireEvent.click(await screen.findByRole("button", { name: "Add existing account" }));
    fireEvent.change(screen.getByLabelText("E-mail addresses"), { target: { value: "ann@elsewhere.io" } });
    fireEvent.change(screen.getByLabelText("Role in the organization"), { target: { value: "admin" } });
    fireEvent.click(screen.getByRole("button", { name: "Add to organization" }));

    expect(await screen.findByText("1 of 1 person added")).toBeInTheDocument();
    expect(JSON.parse(String((called("POST", "/platform/organizations/org_acme/members")?.[1] as RequestInit).body))).toEqual({ members: [{ email: "ann@elsewhere.io", role: "admin" }] });
    expect(called("POST", "/platform/organizations/org_acme/invitations")).toBeUndefined(); // nothing to accept: no invitation
    expect(screen.getByLabelText("E-mail addresses")).toHaveValue(""); // what went through is cleared
  });

  it("has the budget and the models of this organization on the Limits & Models tab", async () => {
    open();
    await openOrg("Acme Ltd");
    fireEvent.click(await screen.findByRole("tab", { name: "Limits & Models" }));
    expect(await screen.findByRole("heading", { name: "Model access" })).toBeInTheDocument();
    expect(await screen.findByLabelText(/Select specific models/)).toBeInTheDocument();
    expect(called("GET", "/platform/organizations/org_acme/limits")).toBeDefined();
  });

  it("lays the people and the way to add more out side by side, and the budget and the models side by side", async () => {
    open();
    await openOrg("Acme Ltd");
    const people = (await screen.findByRole("heading", { name: "People" })).closest(".org-detail");
    expect(people).not.toBeNull();
    expect(within(people as HTMLElement).getByRole("heading", { name: "Add people" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("tab", { name: "Limits & Models" }));
    const budget = (await screen.findByRole("heading", { name: "Monthly budget & limits" })).closest(".limits-cols");
    const models = (await screen.findByRole("heading", { name: "Model access" })).closest(".limits-cols");
    expect(budget).not.toBeNull();
    expect(budget).toBe(models); // two cards of one grid
  });

  it("keeps the summary in view above the tabs, and says what it is built from", async () => {
    limitsOverride = { limits: { monthly_budget_usd: 1000, budget_mode: "hard", tokens_per_minute: null, allowed_models: ["haiku", "luna"] }, status: { spent_usd: 412, percent: 41.2, state: "ok" }, effective_models: ["haiku", "luna"] };
    open();
    await openOrg("Acme Ltd");
    const summary = within(await screen.findByRole("region", { name: "Summary" }));
    expect(await summary.findByText("$1,000.00")).toBeInTheDocument();
    expect(summary.getByText(/\$412\.00 used \(41\.2%\)/)).toBeInTheDocument();
    expect(summary.getByText("Hard limit")).toBeInTheDocument();
    expect(summary.getByText("2 models")).toBeInTheDocument();
    expect(summary.getByText("Its own list")).toBeInTheDocument();
    expect(summary.getByText("3 active")).toBeInTheDocument();
    expect(summary.getByText("2 administrators")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: "Invitations (1)" }));
    expect(screen.getByRole("region", { name: "Summary" })).toBeInTheDocument(); // still there on another tab
  });

  it("says plainly that there is no budget, no limit type, and the platform default for the models", async () => {
    open();
    await openOrg("Acme Ltd");
    const summary = within(await screen.findByRole("region", { name: "Summary" }));
    expect(await summary.findByText("No budget")).toBeInTheDocument();
    expect(summary.getByText("None")).toBeInTheDocument();
    expect(summary.getByText("Every model")).toBeInTheDocument();
    expect(summary.getByText("Platform default")).toBeInTheDocument();
  });

  it("shows its domains with their state and when it was created in the header", async () => {
    orgs = [{ tenant_id: "org_acme", name: "Acme Ltd", created_at: "2026-11-02T10:00:00.000Z", domains: [{ domain: "acme.com", state: "pending" }] }, ...orgs.slice(1)];
    serve();
    open();
    await openOrg("Acme Ltd");
    expect(screen.getByText("acme.com")).toBeInTheDocument();
    expect(screen.getByText("Pending")).toBeInTheDocument();
    expect(screen.getByText(/Created 2 Nov 2026/)).toBeInTheDocument();
  });

  it("shows the newest five changes on the Limits & Models tab and all of them under Changes", async () => {
    const line = (id: number) => ({ id, at: `2026-11-0${id}T09:00:00Z`, actor_id: "user_s", actor_role: "supervisor", about: "organization", workspace_id: null, field: "tokens_per_minute", before: null, after: id * 1000 });
    limitsOverride = { audit: [7, 6, 5, 4, 3, 2, 1].map(line) };
    open();
    await openOrg("Acme Ltd");
    fireEvent.click(await screen.findByRole("tab", { name: "Limits & Models" }));
    const recent = within(await screen.findByRole("table", { name: /Changes to this organization/ }));
    expect(recent.getAllByRole("row")).toHaveLength(1 + 5);
    fireEvent.click(screen.getByRole("button", { name: "View all changes" }));
    const all = within(await screen.findByRole("table", { name: /Changes to this organization/ }));
    expect(all.getAllByRole("row")).toHaveLength(1 + 7);
    expect(screen.getByText(/People added, invited or removed are not recorded here/)).toBeInTheDocument();
  });

  it("loads older changes a page at a time, and stops when there are no more", async () => {
    const line = (id: number) => ({ id, at: "2026-11-01T09:00:00Z", actor_id: "user_s", actor_role: "supervisor", about: "organization", workspace_id: null, field: "tokens_per_minute", before: null, after: id });
    limitsOverride = { audit: Array.from({ length: 25 }, (_, n) => line(100 - n)) };
    older = [line(70), line(69)];
    open();
    await openOrg("Acme Ltd");
    fireEvent.click(await screen.findByRole("tab", { name: "Changes" }));
    fireEvent.click(await screen.findByRole("button", { name: "Show older changes" }));
    await waitFor(() => expect(within(screen.getByRole("table", { name: /Changes to this organization/ })).getAllByRole("row")).toHaveLength(1 + 27));
    expect(called("GET", "/platform/organizations/org_acme/limits/audit?limit=25&before=76")).toBeDefined(); // after the oldest one shown
    expect(screen.queryByRole("button", { name: "Show older changes" })).toBeNull(); // a short page: that was the end
  });

  it("keeps the open organization in the address, so Back and the menu's Organizations entry lead to the list", async () => {
    open();
    await openOrg("Acme Ltd");
    expect(nav.get()).toBe("org=org_acme");
    act(() => nav.set("")); // the browser's Back, or the menu's Organizations entry
    expect(await screen.findByRole("table", { name: "Organizations" })).toBeInTheDocument();
  });

  it("has a plain Back to organizations button, and the breadcrumb, that return to the list", async () => {
    open();
    await openOrg("Acme Ltd");
    fireEvent.click(screen.getByRole("button", { name: "Back to organizations" }));
    expect(await screen.findByRole("table", { name: "Organizations" })).toBeInTheDocument();
    expect(nav.get()).toBe("");

    await openOrg("Acme Ltd");
    fireEvent.click(screen.getByRole("button", { name: "Organizations" }));
    expect(await screen.findByRole("table", { name: "Organizations" })).toBeInTheDocument();
  });

  it("says so, and shows the list, when the organization in the address is not there", async () => {
    open(true, "?org=org_ghost");
    expect(await screen.findByText(/That organization was not found/)).toBeInTheDocument();
    expect(screen.getByRole("table", { name: "Organizations" })).toBeInTheDocument();
  });

  it("opens the Members tab from the Members card, and the budget card is a link to this organization's usage", async () => {
    open();
    await openOrg("Acme Ltd");
    fireEvent.click(await screen.findByRole("tab", { name: "Limits & Models" }));
    const summary = within(screen.getByRole("region", { name: "Summary" }));
    expect(summary.getByRole("link", { name: /Monthly budget/ })).toHaveAttribute("href", "/app/usage?org=org_acme&name=Acme%20Ltd");
    fireEvent.click(summary.getByRole("button", { name: /Members/ }));
    expect(screen.getByRole("tab", { name: /^Members/, selected: true })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("heading", { name: "People" })).toHaveFocus());
  });

  it("opens Limits & Models and puts the cursor on the models from the Allowed models card, and on the limit type from the Limit type card", async () => {
    limitsOverride = { limits: { monthly_budget_usd: 100, budget_mode: "soft", tokens_per_minute: null, allowed_models: ["haiku"] } };
    open();
    await openOrg("Acme Ltd");
    const summary = within(await screen.findByRole("region", { name: "Summary" }));
    fireEvent.click(await summary.findByRole("button", { name: /Allowed models/ }));
    expect(screen.getByRole("tab", { name: "Limits & Models", selected: true })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByLabelText(/Select specific models/)).toHaveFocus());

    fireEvent.click(screen.getByRole("tab", { name: /^Members/ }));
    fireEvent.click(summary.getByRole("button", { name: /Limit type/ }));
    await waitFor(() => expect(screen.getByLabelText(/Soft limit/)).toHaveFocus());
  });

  it("falls back to the No budget tick box when the budget box is off", async () => {
    open();
    await openOrg("Acme Ltd");
    const summary = within(await screen.findByRole("region", { name: "Summary" }));
    fireEvent.click(await summary.findByRole("button", { name: /Limit type/ }));
    await waitFor(() => expect(screen.getByLabelText("No budget (unlimited)")).toHaveFocus()); // no budget: nothing to choose between hard and soft
  });

  it("opens straight to an organization from a link on another page", async () => {
    open(true, "?org=org_beta");
    expect(await screen.findByRole("heading", { name: "Beta Co", level: 1 })).toBeInTheDocument();
  });
});
