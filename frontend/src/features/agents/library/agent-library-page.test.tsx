import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { WorkspaceUserProvider } from "@/hooks/use-workspace-user";
import { ApiError } from "@/lib/api";
import type { RegistryAgent } from "@/lib/types";

import AgentLibraryPage from "./agent-library-page";

const push = vi.fn();
const replace = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push, replace }), usePathname: () => "/app/agents/library" }));

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const agent = (over: Partial<RegistryAgent>): RegistryAgent => ({ name: "billing", description: "Answers questions about billing", version: 1, handoff_mode: "none", handoffs: [], tools: ["calculator"], model: null, source: "organization", model_id: null, ...over });
const LEDGER = agent({ name: "ledger", description: "Closes the books", project_id: "p1", project_name: "Finance" });
const CONTRACTS = agent({ name: "contracts", description: "Reads contracts", project_id: "p2", project_name: "Legal", tools: ["calculator", "date"], handoff_mode: "model", handoffs: ["ledger"] });
const LOOSE = agent({ name: "billing" });
const GENERAL = agent({ name: "general-assistant", description: "Default assistant for general questions", source: "platform", tools: [] });
const SPACES = [{ id: "p1", name: "Finance", description: "", collection_count: 1, can: { edit: true, manage: true } }, { id: "p2", name: "Legal", description: "", collection_count: 0, can: { edit: true, manage: true } }];

let library: RegistryAgent[];
function serve(over: (path: string) => unknown = () => undefined) {
  apiRequest.mockImplementation(async (path: string) => {
    const custom = over(path);
    if (custom instanceof Error) throw custom;
    if (custom !== undefined) return custom;
    if (path === "/agents") return library;
    if (path === "/agents/options") return { tools: [], models: [], limits: { max_steps: 10, instructions_chars: 8000, agents_per_organization: 50 } };
    if (path === "/projects") return SPACES;
    return undefined;
  });
}
function open(admin: boolean) {
  return render(
    <WorkspaceUserProvider user={{ workos_id: "u1", tenant_id: "org_1", role: admin ? "admin" : "member", features: { agent_admin: admin } }}>
      <AgentLibraryPage />
    </WorkspaceUserProvider>
  );
}
const ready = () => screen.findByRole("list", { name: "Agents" });
const names = () => screen.getAllByRole("link", { name: /^Open / }).map((link) => link.getAttribute("aria-label")!.replace("Open ", ""));
const chip = (label: RegExp | string) => within(screen.getByRole("group", { name: "Where the agent lives" })).getByRole("button", { name: label });
const hoursAgo = (hours: number) => new Date(Date.now() - hours * 3_600_000).toISOString();

beforeEach(() => {
  apiRequest.mockReset();
  push.mockReset();
  replace.mockReset();
  library = [LOOSE, CONTRACTS, GENERAL, LEDGER];
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); window.localStorage.clear(); window.history.replaceState(null, "", "/"); });

describe("Agent library", () => {
  it("shows every agent as one card, in name order, under chips for where they live with their counts", async () => {
    serve();
    open(false);
    await ready();
    expect(names()).toEqual(["billing", "contracts", "general-assistant", "ledger"]);
    const chips = within(screen.getByRole("group", { name: "Where the agent lives" })).getAllByRole("button").map((item) => item.textContent);
    expect(chips).toEqual(["All4", "Platform1", "Finance1", "Legal1", "Organization-wide1"]);
    expect(chip(/^All/)).toHaveAttribute("aria-pressed", "true");
  });

  it("filters to a chip's agents, and back to all", async () => {
    serve();
    open(false);
    await ready();
    fireEvent.click(chip(/^Finance/));
    expect(names()).toEqual(["ledger"]);
    expect(chip(/^Finance/)).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(chip(/^Platform/));
    expect(names()).toEqual(["general-assistant"]);
    fireEvent.click(chip(/^All/));
    expect(names()).toHaveLength(4);
  });

  it("has no chip for a place with no agents, and none at all when there is only one place", async () => {
    library = [LEDGER];
    serve();
    open(false);
    await ready();
    expect(screen.queryByRole("group", { name: "Where the agent lives" })).toBeNull();
    cleanup();
    library = [LEDGER, GENERAL];
    open(false);
    await ready();
    expect(screen.queryByRole("button", { name: /^Organization-wide/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Legal/ })).toBeNull();
  });

  it("shows on each card the name, description, Live, its tools and model as tags, and a quiet Platform tag first for a platform agent", async () => {
    library = [GENERAL, { ...LEDGER, tools: ["calculator", "date", "lookup", "extra_tool"], model: "gpt4o" }];
    serve();
    open(false);
    await ready();
    const platform = screen.getByRole("link", { name: "Open general-assistant" });
    expect(platform).toHaveTextContent("Default assistant for general questions");
    expect(platform).toHaveTextContent("Live");
    expect(within(platform).getByText("Platform")).toHaveClass("agent-tag--muted");
    const ledger = screen.getByRole("link", { name: "Open ledger" });
    expect(within(ledger).getAllByText(/Calculator|Date|Lookup|Extra tool|gpt4o|\+\d/).map((item) => item.textContent)).toEqual(["Calculator", "Date", "Lookup", "+2"]);
    expect(within(ledger).queryByText("Platform")).toBeNull();
    expect(screen.queryByText("Built-in")).toBeNull();
  });

  it("shows an Update waiting chip when the list says a version is waiting", async () => {
    library = [{ ...LEDGER, staging_version: 3 }, CONTRACTS];
    serve();
    open(true);
    await ready();
    expect(within(screen.getByRole("link", { name: "Open ledger" })).getByText("Update waiting")).toHaveAttribute("title", "Version 3 is waiting on staging");
    expect(within(screen.getByRole("link", { name: "Open contracts" })).queryByText("Update waiting")).toBeNull();
  });

  it("says when an agent was last updated when the API says so, and nothing when it does not", async () => {
    library = [{ ...LEDGER, updated_at: hoursAgo(2) }, CONTRACTS];
    serve();
    open(false);
    await ready();
    expect(screen.getByRole("link", { name: "Open ledger" })).toHaveTextContent("Updated 2 hours ago");
    expect(screen.getByRole("link", { name: "Open contracts" })).not.toHaveTextContent("Updated");
    expect(screen.getByRole("link", { name: "Open ledger" })).toHaveTextContent("View details");
  });

  it("opens an agent on its own page from the card", async () => {
    serve();
    open(false);
    expect(await screen.findByRole("link", { name: "Open ledger" })).toHaveAttribute("href", "/app/agents/library/ledger");
  });

  it("offers an administrator Edit for the organization's agents and Customize for a platform agent in the menu, and a member neither", async () => {
    serve();
    open(true);
    await ready();
    fireEvent.click(screen.getByRole("button", { name: "More actions for ledger" }));
    const menu = screen.getByRole("menu", { name: "Actions for ledger" });
    expect(within(menu).getAllByRole("menuitem").map((item) => item.textContent?.trim())).toEqual(["Edit"]);
    expect(within(menu).getByRole("menuitem", { name: "Edit" })).toHaveAttribute("href", "/app/agents/library/ledger");
    fireEvent.keyDown(menu, { key: "Escape" });
    fireEvent.click(screen.getByRole("button", { name: "More actions for general-assistant" }));
    const platform = screen.getByRole("menu", { name: "Actions for general-assistant" });
    expect(within(platform).getByRole("menuitem", { name: "Customize" })).toHaveAttribute("href", "/app/agents/new?from=general-assistant");
    expect(within(platform).queryByRole("menuitem", { name: "Edit" })).toBeNull();
    cleanup();
    open(false);
    await ready();
    expect(screen.queryByRole("button", { name: /More actions for/ })).toBeNull();
  });

  it("closes the menu on Escape (returning to its button), on a click elsewhere, and when the item is used", async () => {
    serve();
    open(true);
    await ready();
    const trigger = screen.getByRole("button", { name: "More actions for ledger" });
    fireEvent.click(trigger);
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    fireEvent.keyDown(screen.getByRole("menu"), { key: "Escape" });
    expect(screen.queryByRole("menu")).toBeNull();
    expect(trigger).toHaveFocus();
    fireEvent.click(trigger);
    fireEvent.mouseDown(document.body);
    expect(screen.queryByRole("menu")).toBeNull();
    fireEvent.click(trigger);
    fireEvent.click(within(screen.getByRole("menu")).getByRole("menuitem", { name: "Edit" }));
    expect(screen.queryByRole("menu")).toBeNull();
  });

  it("offers New agent to an administrator only, and says who can change agents", async () => {
    serve();
    open(true);
    expect(await screen.findByRole("link", { name: "New agent" })).toHaveAttribute("href", "/app/agents/new");
    cleanup();
    open(false);
    await ready();
    expect(screen.queryByRole("link", { name: "New agent" })).toBeNull();
    expect(screen.getByText("Administrators can create and change agents.")).toBeInTheDocument();
  });

  it("narrows the list by name, description, tag or model, and tells you when nothing matches, with a way back", async () => {
    library = [LOOSE, { ...CONTRACTS, model: "gpt4o" }, GENERAL, LEDGER];
    serve();
    open(false);
    await ready();
    const search = screen.getByLabelText("Search agents");
    fireEvent.change(search, { target: { value: "books" } });
    expect(names()).toEqual(["ledger"]);
    fireEvent.change(search, { target: { value: "gpt4o" } });
    expect(names()).toEqual(["contracts"]);
    fireEvent.change(search, { target: { value: "date" } });
    expect(names()).toEqual(["contracts"]);
    fireEvent.change(search, { target: { value: "zzz" } });
    expect(screen.getByText("No agents match.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(names()).toHaveLength(4);
    expect(search).toHaveValue("");
  });

  it("clears the chip too when clearing filters", async () => {
    serve();
    open(false);
    await ready();
    fireEvent.click(chip(/^Finance/));
    fireEvent.change(screen.getByLabelText("Search agents"), { target: { value: "contracts" } });
    expect(screen.getByText("No agents match.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(chip(/^All/)).toHaveAttribute("aria-pressed", "true");
    expect(names()).toHaveLength(4);
  });

  it("offers a status filter only when some agent has an update waiting, and filters by it", async () => {
    serve();
    open(true);
    await ready();
    expect(screen.queryByRole("combobox", { name: "Status" })).toBeNull();
    cleanup();
    library = [{ ...LEDGER, staging_version: 2 }, CONTRACTS];
    open(true);
    await ready();
    const status = screen.getByRole("combobox", { name: "Status" });
    expect(within(status).getAllByRole("option").map((item) => item.textContent)).toEqual(["All statuses", "Live", "Update waiting"]);
    fireEvent.change(status, { target: { value: "waiting" } });
    expect(names()).toEqual(["ledger"]);
    fireEvent.change(status, { target: { value: "live" } });
    expect(names()).toEqual(["contracts", "ledger"]);
  });

  it("sorts by name, by most recently updated (agents with no time last), and with starred ones first", async () => {
    library = [
      agent({ name: "alpha", updated_at: hoursAgo(30) }),
      agent({ name: "bravo" }),
      agent({ name: "charlie", updated_at: hoursAgo(1) }),
      agent({ name: "delta", updated_at: hoursAgo(5) })
    ];
    serve();
    open(false);
    await ready();
    expect(names()).toEqual(["alpha", "bravo", "charlie", "delta"]);
    fireEvent.change(screen.getByRole("combobox", { name: "Sort" }), { target: { value: "updated" } });
    expect(names()).toEqual(["charlie", "delta", "alpha", "bravo"]);
    fireEvent.click(screen.getByRole("button", { name: "Star delta" }));
    fireEvent.click(screen.getByRole("button", { name: "Star bravo" }));
    fireEvent.change(screen.getByRole("combobox", { name: "Sort" }), { target: { value: "starred" } });
    expect(names()).toEqual(["bravo", "delta", "alpha", "charlie"]);
  });

  it("switches between a grid and a list, and remembers the layout, the order and the chip", async () => {
    serve();
    open(false);
    await ready();
    expect(screen.getByRole("list", { name: "Agents" })).toHaveClass("agent-cards--grid");
    expect(screen.getByRole("button", { name: "Grid view" })).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(screen.getByRole("button", { name: "List view" }));
    expect(screen.getByRole("list", { name: "Agents" })).toHaveClass("agent-cards--list");
    fireEvent.change(screen.getByRole("combobox", { name: "Sort" }), { target: { value: "updated" } });
    fireEvent.click(chip(/^Finance/));
    expect(JSON.parse(window.localStorage.getItem("agent-library-prefs")!)).toEqual({ layout: "list", sort: "updated", chip: "workspace:p1" });
    cleanup();
    open(false);
    await ready();
    expect(screen.getByRole("list", { name: "Agents" })).toHaveClass("agent-cards--list");
    expect(screen.getByRole("combobox", { name: "Sort" })).toHaveValue("updated");
    expect(chip(/^Finance/)).toHaveAttribute("aria-pressed", "true");
    expect(names()).toEqual(["ledger"]);
  });

  it("shows everything when the remembered chip no longer has agents", async () => {
    window.localStorage.setItem("agent-library-prefs", JSON.stringify({ layout: "grid", sort: "name", chip: "workspace:gone" }));
    serve();
    open(false);
    await ready();
    expect(chip(/^All/)).toHaveAttribute("aria-pressed", "true");
    expect(names()).toHaveLength(4);
  });

  it("stars an agent on this device, remembers it, and unstars it", async () => {
    serve();
    open(false);
    await ready();
    const star = screen.getByRole("button", { name: "Star ledger" });
    expect(star).toHaveAttribute("aria-pressed", "false");
    expect(star).toHaveAttribute("title", "Starred on this device");
    fireEvent.click(star);
    expect(screen.getByRole("button", { name: "Unstar ledger" })).toHaveAttribute("aria-pressed", "true");
    expect(JSON.parse(window.localStorage.getItem("agent-library-stars")!)).toEqual(["ledger"]);
    cleanup();
    open(false);
    await ready();
    expect(await screen.findByRole("button", { name: "Unstar ledger" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Unstar ledger" }));
    expect(JSON.parse(window.localStorage.getItem("agent-library-stars")!)).toEqual([]);
  });

  it("still works when the browser refuses to store anything", async () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("denied"); });
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("denied"); });
    serve();
    open(false);
    await ready();
    fireEvent.click(screen.getByRole("button", { name: "Star ledger" }));
    expect(screen.getByRole("button", { name: "Unstar ledger" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "List view" }));
    expect(screen.getByRole("list", { name: "Agents" })).toHaveClass("agent-cards--list");
  });

  it("ignores saved preferences it cannot read", async () => {
    window.localStorage.setItem("agent-library-prefs", "{not json");
    window.localStorage.setItem("agent-library-stars", JSON.stringify({ not: "a list" }));
    serve();
    open(false);
    await ready();
    expect(screen.getByRole("list", { name: "Agents" })).toHaveClass("agent-cards--grid");
    expect(screen.queryByRole("button", { name: /^Unstar/ })).toBeNull();
  });

  it("shows the hand-off map, and opening an agent from it goes to the agent's page", async () => {
    serve();
    open(false);
    await ready();
    fireEvent.click(screen.getByRole("button", { name: /Hand-off map/ }));
    const map = await screen.findByRole("region", { name: "Hand-off map" });
    expect(within(map).getByRole("list", { name: "Hand-offs" })).toHaveTextContent("contracts may hand off to ledger");
    fireEvent.click(within(map).getByRole("button", { name: /^ledger\./ }));
    expect(push).toHaveBeenCalledWith("/app/agents/library/ledger");
  });

  it("shows the Agents and Agent library tabs, with the library current", async () => {
    serve();
    open(false);
    await ready();
    expect(screen.getByRole("link", { name: "Agent library" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "Runs" })).toHaveAttribute("href", "/app/agents");
  });

  it("says why when the agents could not be loaded", async () => {
    serve((path) => (path === "/agents" ? new ApiError("The registry is unreachable.", 503) : undefined));
    open(false);
    expect(await screen.findByText("The registry is unreachable.")).toBeInTheDocument();
  });

  it("invites an administrator to write the first agent of an empty library", async () => {
    library = [];
    serve();
    open(true);
    expect(await screen.findByText("There are no agents yet. Use New agent to write the first one.")).toBeInTheDocument();
  });
});

describe("Agent library: an approved request in the address", () => {
  const at = (search: string) => window.history.replaceState(null, "", `/app/agents/library${search}`);

  it("carries a request to build an agent to the new-agent page, keeping what the address says", async () => {
    at("?request=req_77&name=Ticket%20Triage&purpose=Sorts%20tickets&project=p1");
    serve();
    open(true);
    await ready();
    expect(replace).toHaveBeenCalledWith("/app/agents/new?request=req_77&name=Ticket%20Triage&purpose=Sorts%20tickets&project=p1");
  });

  it("carries a request to delete an agent to that agent's page", async () => {
    at("?request=req_88&delete=ledger&project=p1");
    serve();
    open(true);
    await ready();
    expect(replace).toHaveBeenCalledWith("/app/agents/library/ledger?request=req_88&delete=ledger&project=p1");
  });

  it("does nothing for someone who may not change agents, or for an address with no request id", async () => {
    at("?request=req_77&name=Ticket%20Triage");
    serve();
    open(false);
    await ready();
    cleanup();
    at("?name=Ticket%20Triage");
    open(true);
    await ready();
    expect(replace).not.toHaveBeenCalled();
  });
});
