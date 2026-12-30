import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { InspectorResult } from "@/lib/access-inspector";
import { BOB_RESULT, FIN_RESULT } from "@/lib/access-inspector-fixture";
import type { AccessMatrixSnapshot } from "@/lib/access-matrix";
import { SNAPSHOT } from "@/lib/access-matrix-fixture";
import { ApiError } from "@/lib/api";

import AccessOverviewPage from "./access-overview-page";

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
    usePathname: () => "/app/access-overview",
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

let snapshot: AccessMatrixSnapshot;
/** When set, the slow access snapshot answers through this (a promise that does not resolve, or one that fails). */
let matrixAnswer: (() => Promise<AccessMatrixSnapshot>) | null;
/** What the server says about a subject; may look at the request. */
let subject: (params: URLSearchParams) => InspectorResult | Error;
let onWrite: (path: string, init?: RequestInit) => unknown;

const subjectCalls = () => apiRequest.mock.calls.map(([path]) => String(path)).filter((path) => path.startsWith("/org/access/subject"));
const writes = () => apiRequest.mock.calls.filter(([path]) => !String(path).startsWith("/org/"));

beforeEach(() => {
  apiRequest.mockReset();
  nav.set("");
  vi.spyOn(window.history, "replaceState").mockImplementation((_state, _title, url) => nav.set(String(url).split("?")[1] ?? ""));
  snapshot = SNAPSHOT;
  matrixAnswer = null;
  subject = (params) => (params.get("id") === "fin" ? FIN_RESULT : BOB_RESULT);
  onWrite = () => undefined;
  apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
    if (path === "/org/access/matrix") return matrixAnswer ? matrixAnswer() : snapshot;
    if (path === "/org/members") return snapshot.people.map((person) => ({ user_id: person.id, name: person.name, email: person.email, role: person.org_role }));
    if (path === "/org/groups") return snapshot.groups.map((group) => ({ id: group.id, name: group.name, description: "" }));
    if (path.startsWith("/org/access/subject")) {
      const found = subject(new URL(path, "http://x").searchParams);
      if (found instanceof Error) throw found;
      return found;
    }
    const result = onWrite(path, init);
    if (result instanceof Error) throw result;
    return result;
  });
});
afterEach(cleanup);

const open = async (search = "") => {
  nav.set(search);
  render(<AccessOverviewPage />);
  await waitFor(() => expect(screen.queryByRole("tab", { name: "Overview" })).toBeInTheDocument());
};
const card = (name: string) => screen.getByRole("article", { name });
/** Bob's answer under another name, for tests that show several people. */
const answerFor = (params: URLSearchParams): InspectorResult => {
  const id = params.get("id");
  if (id === "fin") return FIN_RESULT;
  if (id === "ada") return { ...BOB_RESULT, subject: { ...BOB_RESULT.subject, id: "ada", name: "Ada Lovelace", email: "ada@x.io" } };
  return BOB_RESULT;
};
/** The "Person or group" list: its button opens it, and the options inside are checkboxes. */
const whoButton = () => screen.getByRole("button", { name: /^Person or group/ });
const openWho = () => { fireEvent.click(whoButton()); return screen.getByRole("dialog", { name: "Choose people and groups" }); };
const tick = (name: RegExp | string) => fireEvent.click(within(screen.getByRole("dialog", { name: "Choose people and groups" })).getByRole("checkbox", { name }));
const manyWorkspaces = (count: number): AccessMatrixSnapshot => ({
  ...SNAPSHOT,
  projects: Array.from({ length: count }, (_, n) => ({ id: `w${n}`, name: `Space ${String(n).padStart(2, "0")}` })),
  collections: [],
  grants: Array.from({ length: count }, (_, n) => ({ subject: { kind: "person" as const, id: "ada" }, resource: { kind: "project" as const, id: `w${n}` }, role: "viewer" })).slice(0, 3),
  memberships: []
});

describe("the page", () => {
  it("has the two views as tabs, with the Overview first", async () => {
    await open();
    expect(screen.getByRole("heading", { level: 1, name: "Access overview" })).toBeInTheDocument();
    expect(screen.getAllByRole("tab").map((tab) => tab.textContent)).toEqual(["Overview", "Check access"]);
    expect(screen.getByRole("tab", { name: "Overview" })).toHaveAttribute("aria-selected", "true");
  });

  it("puts the view in the address when a tab is chosen", async () => {
    await open();
    fireEvent.click(screen.getByRole("tab", { name: "Check access" }));
    expect(nav.get()).toBe("tab=check");
    expect(screen.getByText("Choose people or groups to see what they can do.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: "Overview" }));
    expect(nav.get()).toBe("");
  });

  it("shows why when the overview cannot be loaded", async () => {
    apiRequest.mockRejectedValue(new ApiError("The access overview needs WorkOS authentication.", 503));
    render(<AccessOverviewPage />);
    expect(await screen.findByRole("alert")).toHaveTextContent("The access overview needs WorkOS authentication.");
  });
});

describe("Overview", () => {
  it("shows the organization on top and one box per workspace, organization-wide first", async () => {
    await open();
    expect(within(screen.getByRole("region", { name: "Organization" })).getByText("4 people · 2 groups · 2 workspaces")).toBeInTheDocument();
    const boxes = within(screen.getByRole("list", { name: "Workspaces" })).getAllByRole("article");
    expect(boxes.map((box) => box.getAttribute("aria-label"))).toEqual(["Organization-wide", "Finance", "Engineering"]);

    const finance = within(card("Finance"));
    expect(finance.getByText("People").nextElementSibling).toHaveTextContent("4");
    expect(finance.getByText("1 via groups")).toBeInTheDocument();
    expect(finance.getByText("Groups").nextElementSibling).toHaveTextContent("2");
    expect(finance.getByText("Folders").nextElementSibling).toHaveTextContent("1");

    const organization = within(card("Organization-wide"));
    expect(organization.getByText("Folders").nextElementSibling).toHaveTextContent("2");
    expect(organization.queryByText("People")).toBeNull();
  });

  it("opens Check access narrowed to the workspace from Inspect", async () => {
    await open();
    fireEvent.click(screen.getByRole("button", { name: "Inspect Finance" }));
    expect(nav.get()).toBe("tab=check&project=p1");
    expect(screen.getByRole("tab", { name: "Check access" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("button", { name: /Workspaces\s*Finance/ })).toBeInTheDocument();
    expect(subjectCalls()).toEqual([]); // nobody chosen yet
  });

  it("offers Inspect on the organization-wide box too, with its own filter", async () => {
    await open();
    fireEvent.click(screen.getByRole("button", { name: "Inspect Organization-wide" }));
    expect(nav.get()).toBe("tab=check&project=organization");
  });

  it("warns when the list of people was cut short", async () => {
    snapshot = { ...SNAPSHOT, truncated: true };
    await open();
    expect(await screen.findByRole("status")).toHaveTextContent("Showing the first 4 people.");
  });

  it("becomes a searchable, sortable table above twelve workspaces", async () => {
    snapshot = manyWorkspaces(13);
    await open();
    const table = await screen.findByRole("table");
    expect(screen.queryByRole("list", { name: "Workspaces" })).toBeNull();
    const names = () => within(table).getAllByRole("rowheader").map((header) => header.textContent);
    expect(names().slice(0, 3)).toEqual(["Organization-wide", "Space 00", "Space 01"]);
    expect(within(table).getAllByRole("columnheader").map((header) => header.textContent?.replace(/ \(.*\)/, ""))).toEqual(["Workspace", "People", "Via groups", "Groups", "Folders", "Inspect"]);

    fireEvent.click(within(table).getByRole("button", { name: /^People/ })); // low to high: the ones nobody has come first
    expect(names()[1]).toBe("Space 03");
    fireEvent.click(within(table).getByRole("button", { name: /^People/ })); // high to low
    expect(names().slice(1, 4)).toEqual(["Space 00", "Space 01", "Space 02"]);
    expect(within(table).getByRole("columnheader", { name: /People/ })).toHaveAttribute("aria-sort", "descending");

    fireEvent.change(screen.getByRole("searchbox", { name: "Search workspaces" }), { target: { value: "space 07" } });
    expect(names()).toEqual(["Space 07"]);
    fireEvent.change(screen.getByRole("searchbox", { name: "Search workspaces" }), { target: { value: "zzz" } });
    expect(screen.getByText("No workspaces match that search.")).toBeInTheDocument();

    fireEvent.change(screen.getByRole("searchbox", { name: "Search workspaces" }), { target: { value: "space 05" } });
    fireEvent.click(screen.getByRole("button", { name: "Inspect Space 05" }));
    expect(nav.get()).toBe("tab=check&project=w5");
  });

  it("keeps the boxes at twelve workspaces", async () => {
    snapshot = manyWorkspaces(12);
    await open();
    expect(await screen.findByRole("list", { name: "Workspaces" })).toBeInTheDocument();
    expect(screen.queryByRole("table")).toBeNull();
  });
});

describe("Check access", () => {
  it("reads who is in the address and shows a summary, the groups and a card per workspace", async () => {
    await open("tab=check&who=person%3Abob");
    const result = await screen.findByRole("region", { name: "Access of Bob Roy" });
    expect(within(result).getByRole("heading", { name: "Bob Roy" })).toBeInTheDocument();
    expect(within(result).getByText("bob@example.com")).toBeInTheDocument();
    expect(within(result).getByText("Bob Roy (member) can reach 1 of 2 workspaces and 3 folders.")).toBeInTheDocument();
    expect(within(result).queryByText(/Filtered/)).toBeNull();
    expect(within(result).queryByText(/^Showing/)).toBeNull();
    expect(within(result).getByRole("list", { name: "Groups" })).toHaveTextContent("Finance team");
    expect(within(result).getByRole("list", { name: "Groups" })).toHaveTextContent("Viewer on Finance");
    expect(subjectCalls()).toEqual(["/org/access/subject?kind=person&id=bob&scope=access&page=1&page_size=10"]);

    const finance = within(card("Finance"));
    const role = finance.getAllByText("Viewer")[0];
    expect(role).toHaveClass("ao-role");
    expect(role).toHaveAttribute("title", "Can read");
    expect(role).toHaveAttribute("aria-label", "Viewer. Can read");
    expect(finance.getByText("via Finance team")).toBeInTheDocument();
    expect(finance.getByText("1 folder, access through the workspace")).toBeInTheDocument();
  });

  it("starts the cards closed when there are several, and opens one with a button that says so", async () => {
    await open("tab=check&who=person%3Abob");
    await screen.findByRole("article", { name: "Finance" });
    const expand = within(card("Finance")).getByRole("button", { name: "Expand Finance" });
    expect(expand).toHaveAttribute("aria-expanded", "false");
    expect(within(card("Finance")).queryByText("Payroll")).toBeNull();

    fireEvent.click(expand);
    expect(within(card("Finance")).getByRole("button", { name: "Collapse Finance" })).toHaveAttribute("aria-expanded", "true");
    const payroll = within(card("Finance")).getByRole("listitem");
    // Its access is the workspace's, so the row is only a name: nothing repeated.
    expect(payroll).toHaveTextContent(/^Payroll$/);
    expect(payroll).not.toHaveTextContent("Has access");
    expect(payroll).not.toHaveTextContent("Reaches this through the workspace");
    expect(within(payroll).queryByRole("combobox")).toBeNull();
  });

  it("keeps the collections as one line even for a single card, and opens them when the filter chose the workspace", async () => {
    subject = () => ({ ...BOB_RESULT, items: [BOB_RESULT.items[1]], total: 1 });
    await open("tab=check&who=person%3Abob");
    await screen.findByRole("article", { name: "Finance" });
    expect(within(card("Finance")).queryByText("Payroll")).toBeNull();
    expect(within(card("Finance")).getByText("1 folder, access through the workspace")).toBeInTheDocument();
    cleanup();
    await open("tab=check&who=person%3Abob&project=p1");
    await screen.findByRole("article", { name: "Finance" });
    expect(within(card("Finance")).getByText("Payroll")).toBeInTheDocument();
  });

  it("shows a collection with its own chip only when its access differs from the workspace's", async () => {
    const payroll = BOB_RESULT.items[1].collections[0];
    subject = () => ({ ...BOB_RESULT, items: [{ ...BOB_RESULT.items[1], collections: [payroll, { ...payroll, id: "c2", name: "Bonuses", sources: [{ kind: "direct", label: null, role: "viewer" }] }], collections_total: 2 }], total: 1 });
    await open("tab=check&who=person%3Abob");
    await screen.findByRole("article", { name: "Finance" });
    expect(within(card("Finance")).getByText("2 folders: 1 differs from the workspace")).toBeInTheDocument();
    fireEvent.click(within(card("Finance")).getByRole("button", { name: "Expand Finance" }));
    const rows = within(card("Finance")).getAllByRole("listitem");
    expect(rows[0]).toHaveTextContent(/^Payroll$/);
    expect(rows[1]).toHaveTextContent("Bonuses");
    expect(rows[1]).toHaveTextContent("Has access");
    expect(rows[1]).toHaveTextContent("direct");
  });

  it("hides the organization-wide card when there is no organization role, and says so in one quiet line", async () => {
    subject = () => ({ ...BOB_RESULT, items: [{ ...BOB_RESULT.items[0], role: null, can: [], sources: [], has_access: false, collections: [BOB_RESULT.items[0].collections[0]], collections_total: 1 }, BOB_RESULT.items[1]] });
    await open("tab=check&who=person%3Abob");
    await screen.findByRole("article", { name: "Finance" });
    expect(screen.queryByRole("article", { name: "Organization-wide" })).toBeNull();
    expect(screen.getByText("1 legacy folder outside any workspace")).toBeInTheDocument();
  });

  it("explains the role select in a tooltip and to screen readers, not as visible text", async () => {
    await open("tab=check&who=person%3Abob");
    await screen.findByRole("article", { name: "Finance" });
    const select = within(card("Finance")).getByRole("combobox", { name: "Role of Bob Roy on workspace Finance" });
    expect(select).toHaveAttribute("title", "Granted through group Finance team; a direct role adds to it");
    expect(select).toHaveAccessibleDescription("Granted through group Finance team; a direct role adds to it");
    expect(within(card("Finance")).queryByText(/^Granted through/, { selector: "small" })).toBeNull();
  });

  describe("Show details", () => {

    it("starts compact, and a toggle in each card's header row turns the full detail on and off", async () => {
      await open("tab=check&who=person%3Abob");
      await screen.findByRole("article", { name: "Finance" });
      const toggle = screen.getByRole("button", { name: "Show details" });
      expect(toggle).toHaveAttribute("aria-expanded", "false");
      expect(screen.queryByText("Can read", { selector: "small" })).toBeNull();

      fireEvent.click(toggle);
      expect(screen.getByRole("button", { name: "Hide details" })).toHaveAttribute("aria-expanded", "true");
      const finance = within(card("Finance"));
      expect(finance.getByText("Can read", { selector: "small" })).toBeInTheDocument();
      expect(finance.getByText("via group Finance team", { selector: "small" })).toBeInTheDocument();
      expect(finance.getByText("Granted through group Finance team; a direct role adds to it")).toBeInTheDocument();
      fireEvent.click(finance.getByRole("button", { name: "Expand Finance" }));
      const payroll = finance.getByText("Payroll").closest("li") as HTMLElement;
      expect(payroll).toHaveTextContent("Has access");
      expect(payroll).toHaveTextContent("Can read");
      expect(payroll).toHaveTextContent("via workspace Finance");
      expect(payroll).toHaveTextContent("Reaches this through the workspace");

      fireEvent.click(screen.getByRole("button", { name: "Hide details" }));
      expect(screen.getByRole("button", { name: "Show details" })).toHaveAttribute("aria-expanded", "false");
      expect(screen.queryByText("Can read", { selector: "small" })).toBeNull();
    });

    it("also shows the organization-wide card for a legacy collection and each group's roles line", async () => {
      subject = () => ({ ...BOB_RESULT, items: [{ ...BOB_RESULT.items[0], role: null, can: [], sources: [], has_access: false, collections: [BOB_RESULT.items[0].collections[0]], collections_total: 1 }, BOB_RESULT.items[1]] });
      snapshot = { ...SNAPSHOT, grants: SNAPSHOT.grants.filter((grant) => grant.subject.kind !== "group") };
      await open("tab=check&who=person%3Abob");
      await screen.findByRole("article", { name: "Finance" });
      expect(screen.queryByRole("article", { name: "Organization-wide" })).toBeNull();
      expect(screen.getByText("(no workspace roles)")).toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: "Show details" }));
      expect(screen.getByRole("article", { name: "Organization-wide" })).toBeInTheDocument();
      expect(screen.getByRole("list", { name: "Groups" })).toHaveTextContent("no role on any workspace");
      expect(screen.queryByText("(no workspace roles)")).toBeNull();
      expect(screen.queryByText("1 legacy folder outside any workspace")).toBeNull();
    });

    it("is per card: details turned on for one person do not open the card of the next one", async () => {
      await open("tab=check&who=person%3Abob");
      await screen.findByRole("region", { name: "Access of Bob Roy" });
      fireEvent.click(screen.getByRole("button", { name: "Show details" }));
      expect(screen.getByRole("button", { name: "Hide details" })).toHaveAttribute("aria-expanded", "true");
      openWho();
      tick(/Finance team/);
      await screen.findByRole("region", { name: "Access of Finance team" });
      const sectionOf = (key: string) => within(document.querySelector(`[data-who="${key}"]`) as HTMLElement);
      expect(sectionOf("person:bob").getByRole("button", { name: "Hide details" })).toHaveAttribute("aria-expanded", "true");
      expect(sectionOf("group:fin").getByRole("button", { name: "Show details" })).toHaveAttribute("aria-expanded", "false");
    });
  });

  it("writes the groups as one line, with a suffix only when none of them holds a workspace role", async () => {
    await open("tab=check&who=person%3Abob");
    const result = await screen.findByRole("region", { name: "Access of Bob Roy" });
    expect(within(result).queryByText("(no workspace roles)")).toBeNull();
    cleanup();
    snapshot = { ...SNAPSHOT, grants: SNAPSHOT.grants.filter((grant) => grant.subject.kind !== "group") };
    await open("tab=check&who=person%3Abob");
    const again = await screen.findByRole("region", { name: "Access of Bob Roy" });
    expect(within(again).getByText("(no workspace roles)")).toBeInTheDocument();
    expect(within(again).queryByText(/no role on any workspace/)).toBeNull();
  });

  it("hides collections without access until asked, and says a legacy collection is not in a workspace", async () => {
    await open("tab=check&who=person%3Abob");
    await screen.findByRole("article", { name: "Organization-wide" });
    fireEvent.click(within(card("Organization-wide")).getByRole("button", { name: "Expand Organization-wide" }));
    const general = within(card("Organization-wide")).getByRole("listitem");
    expect(general).toHaveTextContent("General");
    expect(general).toHaveTextContent("Has access");
    expect(general).toHaveTextContent("not in a workspace (legacy)");
    expect(general).toHaveTextContent("An administrator moves it into a workspace.");
    expect(general).not.toHaveTextContent("open to everyone");
    expect(screen.queryByText("Board papers")).toBeNull();

    fireEvent.click(screen.getByRole("switch", { name: "Show everything, including no access" }));
    await waitFor(() => expect(screen.getByText("Board papers")).toBeInTheDocument());
    const board = screen.getByText("Board papers").closest("li") as HTMLElement;
    expect(board).toHaveTextContent("No access");
    expect(board).not.toHaveTextContent("Restricted");
  });

  it("says how many collections are shown when the server cut the list", async () => {
    subject = () => ({ ...BOB_RESULT, items: [{ ...BOB_RESULT.items[1], collections_total: 40 }], total: 1 });
    await open("tab=check&who=person%3Abob");
    await screen.findByRole("article", { name: "Finance" });
    fireEvent.click(within(card("Finance")).getByRole("button", { name: "Expand Finance" }));
    expect(await screen.findByText("Showing 1 of 40 folders.")).toBeInTheDocument();
  });

  it("says a workspace role is missing in words", async () => {
    subject = () => ({ ...BOB_RESULT, items: [{ ...BOB_RESULT.items[1], role: null, can: [], sources: [], has_access: false }], total: 1 });
    await open("tab=check&who=person%3Abob&project=p1&scope=selected");
    expect(await screen.findByText("No workspace role")).toBeInTheDocument();
  });

  it("adds a group named on a card, or a member from its list, as a card below", async () => {
    subject = answerFor;
    await open("tab=check&who=person%3Abob");
    fireEvent.click(await screen.findByRole("button", { name: "Finance team" }));
    expect(nav.get()).toBe("tab=check&who=person%3Abob&who=group%3Afin");
    const members = await screen.findByRole("list", { name: "Members" });
    fireEvent.click(within(members).getByRole("button", { name: "Ada Lovelace" }));
    expect(nav.get()).toBe("tab=check&who=person%3Abob&who=group%3Afin&who=person%3Aada");
    expect(await screen.findByRole("region", { name: "Access of Ada Lovelace" })).toBeInTheDocument();
  });

  it("lists people and groups under headings, each with a checkbox, and stays open while several are ticked", async () => {
    await open("tab=check");
    expect(whoButton()).toHaveTextContent("Choose people or groups");
    const popup = openWho();
    expect(within(within(popup).getByRole("list", { name: "People" })).getAllByRole("checkbox")).toHaveLength(4);
    expect(within(within(popup).getByRole("list", { name: "Groups" })).getAllByRole("checkbox").map((box) => (box.closest("label") as HTMLElement).textContent)).toEqual(["Finance teamGroup", "OperationsGroup"]);
    expect(within(popup).getByText(/Pick up to 5; each gets its own card below/)).toBeInTheDocument();
    fireEvent.change(within(popup).getByRole("textbox", { name: "Search people and groups" }), { target: { value: "oper" } });
    expect(within(popup).getAllByRole("checkbox").map((box) => (box.closest("label") as HTMLElement).textContent)).toEqual(["OperationsGroup"]);
    tick(/Operations/);
    expect(nav.get()).toBe("tab=check&who=group%3Aops");
    expect(screen.getByRole("dialog", { name: "Choose people and groups" })).toBeInTheDocument(); // still open
    expect(whoButton()).toHaveTextContent("Operations (group)");
  });

  it("closes the list with Done, and the trigger says how many are chosen, with their names on hover", async () => {
    await open("tab=check");
    openWho();
    tick(/Bob Roy/);
    tick(/Ada Lovelace/);
    expect(whoButton()).toHaveTextContent("2 selected");
    expect(whoButton()).toHaveAttribute("title", "Bob Roy, Ada Lovelace");
    fireEvent.click(within(screen.getByRole("dialog", { name: "Choose people and groups" })).getByRole("button", { name: "Done" }));
    expect(screen.queryByRole("dialog", { name: "Choose people and groups" })).toBeNull();
    expect(whoButton()).toHaveFocus();
  });

  it("searches by email too, and says when nothing matches", async () => {
    await open("tab=check");
    const popup = openWho();
    const search = within(popup).getByRole("textbox", { name: "Search people and groups" });
    fireEvent.change(search, { target: { value: "ada@" } });
    expect(within(popup).getAllByRole("checkbox")).toHaveLength(1);
    fireEvent.change(search, { target: { value: "zzz" } });
    expect(within(popup).getByText("No person or group matches.")).toBeInTheDocument();
  });

  it("closes the list with Escape without changing who, and gives the focus back to its button", async () => {
    await open("tab=check&who=person%3Abob");
    openWho();
    fireEvent.keyDown(screen.getByRole("textbox", { name: "Search people and groups" }), { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: "Choose people and groups" })).toBeNull();
    expect(nav.get()).toBe("tab=check&who=person%3Abob");
    expect(whoButton()).toHaveFocus();
  });

  it("closes the list on a click elsewhere", async () => {
    await open("tab=check");
    openWho();
    fireEvent.mouseDown(document.body);
    expect(screen.queryByRole("dialog", { name: "Choose people and groups" })).toBeNull();
  });

  it("moves between the search box and the options with the arrow keys", async () => {
    await open("tab=check");
    const popup = openWho();
    const search = within(popup).getByRole("textbox", { name: "Search people and groups" });
    search.focus();
    fireEvent.keyDown(search, { key: "ArrowDown" });
    expect(within(popup).getAllByRole("checkbox")[0]).toHaveFocus();
    fireEvent.keyDown(within(popup).getAllByRole("checkbox")[0], { key: "ArrowUp" });
    expect(search).toHaveFocus();
  });

  it("clears every choice with the small clear button", async () => {
    subject = answerFor;
    await open("tab=check&who=person%3Abob&who=person%3Aada");
    await screen.findByRole("region", { name: "Access of Bob Roy" });
    fireEvent.click(screen.getByRole("button", { name: "Clear people and groups" }));
    expect(nav.get()).toBe("tab=check");
    expect(whoButton()).toHaveTextContent("Choose people or groups");
  });

  describe("the workspace filter and the switch", () => {
    it("shows All workspaces, lets several be ticked from a list with its own search, and shows a short count", async () => {
      await open("tab=check&who=person%3Abob");
      const trigger = screen.getByRole("button", { name: /Workspaces\s*All workspaces/ });
      fireEvent.click(trigger);
      const popup = screen.getByRole("dialog", { name: "Choose workspaces" });
      expect(within(popup).getAllByRole("checkbox").map((box) => (box.closest("label") as HTMLElement).textContent)).toEqual(["Organization-wide", "Finance", "Engineering"]);
      fireEvent.change(within(popup).getByRole("textbox", { name: "Search workspaces" }), { target: { value: "eng" } });
      expect(within(popup).getAllByRole("checkbox")).toHaveLength(1);
      fireEvent.change(within(popup).getByRole("textbox", { name: "Search workspaces" }), { target: { value: "" } });
      fireEvent.click(within(popup).getByRole("checkbox", { name: "Finance" }));
      expect(screen.queryByRole("dialog", { name: "Choose workspaces" })).toBeNull(); // the list closes right after a choice
      fireEvent.click(screen.getByRole("button", { name: /Workspaces/ }));
      fireEvent.click(within(screen.getByRole("dialog", { name: "Choose workspaces" })).getByRole("checkbox", { name: "Organization-wide" }));
      expect(nav.get()).toBe("tab=check&who=person%3Abob&project=p1&project=organization");
      expect(screen.getByRole("button", { name: /Workspaces\s*2 of 3 workspaces/ })).toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: /Workspaces/ }));
      fireEvent.click(within(screen.getByRole("dialog", { name: "Choose workspaces" })).getByRole("button", { name: "All workspaces" }));
      expect(nav.get()).toBe("tab=check&who=person%3Abob");
      expect(screen.queryByRole("dialog", { name: "Choose workspaces" })).toBeNull();
    });

    it("closes the workspace list with Escape", async () => {
      await open("tab=check&who=person%3Abob");
      fireEvent.click(screen.getByRole("button", { name: /Workspaces/ }));
      fireEvent.keyDown(screen.getByRole("dialog", { name: "Choose workspaces" }), { key: "Escape" });
      expect(screen.queryByRole("dialog", { name: "Choose workspaces" })).toBeNull();
    });

    it("has ONE switch for everything with no access, which names every workspace in the request when nothing is filtered", async () => {
      await open("tab=check&who=person%3Abob");
      expect(screen.queryByRole("checkbox", { name: /Include workspaces with no access|Show folders without access/ })).toBeNull();
      const toggle = screen.getByRole("switch", { name: "Show everything, including no access" });
      expect(toggle).not.toBeChecked();
      fireEvent.click(toggle);
      expect(nav.get()).toBe("tab=check&who=person%3Abob&scope=selected");
      await waitFor(() => expect(subjectCalls().at(-1)).toBe("/org/access/subject?kind=person&id=bob&project=p1&project=p2&project=organization&scope=selected&page=1&page_size=10"));
      fireEvent.click(screen.getByRole("switch", { name: "Show everything, including no access" }));
      expect(nav.get()).toBe("tab=check&who=person%3Abob");
    });

    it("keeps the chosen workspaces in the request when the switch is on", async () => {
      await open("tab=check&who=person%3Abob&project=p2&scope=selected");
      await waitFor(() => expect(subjectCalls().at(-1)).toContain("project=p2&scope=selected"));
      expect(subjectCalls().at(-1)).not.toContain("project=p1");
    });

    it("says what is shown when filtered, with a quiet Show all link, and no Filtered badge", async () => {
      subject = (params) => ({ ...BOB_RESULT, filtered: params.getAll("project").length > 0, items: [BOB_RESULT.items[1]], total: 1 });
      await open("tab=check&who=person%3Abob&project=p1");
      const result = await screen.findByRole("region", { name: "Access of Bob Roy" });
      expect(within(result).getByText(/^Showing 1 of 2 workspaces\./)).toBeInTheDocument();
      expect(within(result).queryByText(/^Filtered/)).toBeNull();
      fireEvent.click(within(result).getByRole("button", { name: "Show all" }));
      expect(nav.get()).toBe("tab=check&who=person%3Abob");
    });

    it("says who has no access to the filtered workspace and offers the role right there, never contradicting the groups line", async () => {
      subject = (params) => ({ ...BOB_RESULT, summary: { ...BOB_RESULT.summary, workspaces_with_access: 0, collections_with_access: 0 }, filtered: params.getAll("project").length > 0, items: params.getAll("project").length ? [] : BOB_RESULT.items, total: params.getAll("project").length ? 0 : 2 });
      await open("tab=check&who=person%3Abob&project=p2");
      expect(await screen.findByText("Bob Roy has no access to Engineering. Give a role below.")).toBeInTheDocument();
      expect(screen.getByRole("list", { name: "Groups" })).toHaveTextContent("Finance team");
      expect(screen.getByRole("list", { name: "Groups" })).toHaveTextContent("Viewer on Finance");
      const select = screen.getByRole("combobox", { name: "Role of Bob Roy on workspace Engineering" });
      fireEvent.change(select, { target: { value: "editor" } });
      fireEvent.click(screen.getByRole("button", { name: "Save: Role of Bob Roy on workspace Engineering" }));
      await waitFor(() => expect(writes()).toEqual([["/projects/p2/members", { method: "POST", body: JSON.stringify({ user_id: "bob", role: "editor" }) }]]));
      fireEvent.click(screen.getByRole("button", { name: "Clear the workspace filter" }));
      expect(nav.get()).toBe("tab=check&who=person%3Abob");
    });

    it("with nothing at all, points to the show-everything switch as the one next step", async () => {
      subject = () => ({ ...BOB_RESULT, summary: { ...BOB_RESULT.summary, workspaces_with_access: 0, collections_with_access: 0 }, items: [], total: 0 });
      await open("tab=check&who=person%3Abob");
      expect(await screen.findByText("Bob Roy (member) has no access to any workspace.")).toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: "Show everything" }));
      expect(nav.get()).toBe("tab=check&who=person%3Abob&scope=selected");
    });

    it("opens the card of the workspace the filter chose, and drills into a workspace by its name", async () => {
      await open("tab=check&who=person%3Abob&project=p1");
      await screen.findByRole("article", { name: "Finance" });
      expect(within(card("Finance")).getByText("Payroll")).toBeInTheDocument(); // the filter chose it
      expect(within(card("Organization-wide")).queryByRole("button", { name: "Expand Organization-wide" })).toBeInTheDocument();
      fireEvent.click(within(card("Organization-wide")).getByRole("button", { name: "Organization-wide" }));
      expect(nav.get()).toBe("tab=check&who=person%3Abob&project=organization");
    });

    it("drills from a collection name to its workspace", async () => {
      await open("tab=check&who=person%3Abob");
      await screen.findByRole("article", { name: "Finance" });
      fireEvent.click(within(card("Finance")).getByRole("button", { name: "Expand Finance" }));
      fireEvent.click(within(card("Finance")).getByRole("button", { name: "Payroll" }));
      expect(nav.get()).toBe("tab=check&who=person%3Abob&project=p1");
    });
  });

  describe("pages and an old search link", () => {
    it("still reads a search from an old address, says nothing matched, and clears it", async () => {
      subject = (params) => (params.get("q") ? { ...BOB_RESULT, items: [], total: 0 } : BOB_RESULT);
      await open("tab=check&who=person%3Abob&q=zzz");
      expect(await screen.findByText("No workspaces match “zzz”.")).toBeInTheDocument();
      expect(subjectCalls().at(-1)).toContain("q=zzz");
      fireEvent.click(screen.getByRole("button", { name: "Clear search" }));
      expect(nav.get()).toBe("tab=check&who=person%3Abob");
    });

    it("no longer has a search box among the controls", async () => {
      await open("tab=check&who=person%3Abob");
      await screen.findByRole("region", { name: "Access of Bob Roy" });
      expect(screen.queryByRole("searchbox")).toBeNull();
    });

    it("pages ten at a time, with Page X of Y", async () => {
      subject = (params) => ({ ...BOB_RESULT, page: Number(params.get("page")), total: 25 });
      await open("tab=check&who=person%3Abob");
      const pager = await screen.findByRole("navigation", { name: "Pages" });
      expect(pager).toHaveTextContent("Page 1 of 3");
      expect(within(pager).getByRole("button", { name: "Previous" })).toBeDisabled();
      fireEvent.click(within(pager).getByRole("button", { name: "Next" }));
      expect(nav.get()).toBe("tab=check&who=person%3Abob&page=2");
      await waitFor(() => expect(screen.getByRole("navigation", { name: "Pages" })).toHaveTextContent("Page 2 of 3"));
      fireEvent.click(screen.getByRole("button", { name: "Next" }));
      await waitFor(() => expect(screen.getByRole("navigation", { name: "Pages" })).toHaveTextContent("Page 3 of 3"));
      expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
      expect(subjectCalls().at(-1)).toContain("page=3&page_size=10");
    });

    it("has no pager for a single page", async () => {
      await open("tab=check&who=person%3Abob");
      await screen.findByRole("region", { name: "Access of Bob Roy" });
      expect(screen.queryByRole("navigation", { name: "Pages" })).toBeNull();
    });

    it("keeps the previous result on screen, marked busy, while the next page loads", async () => {
      let release: (value: InspectorResult) => void = () => undefined;
      apiRequest.mockImplementation(async (path: string) => {
        if (path === "/org/access/matrix") return snapshot;
        if (path.includes("page=2")) return new Promise<InspectorResult>((resolve) => { release = resolve; });
        return { ...BOB_RESULT, total: 25 };
      });
      await open("tab=check&who=person%3Abob");
      const result = await screen.findByRole("region", { name: "Access of Bob Roy" });
      fireEvent.click(screen.getByRole("button", { name: "Next" }));

      await waitFor(() => expect(screen.getByRole("region", { name: "Access of Bob Roy" })).toHaveAttribute("aria-busy", "true"));
      expect(screen.getByRole("region", { name: "Access of Bob Roy" })).toBe(result);
      expect(document.querySelector(".document-skeleton")).toBeNull();
      await act(async () => { release({ ...BOB_RESULT, page: 2, total: 25 }); });
      await waitFor(() => expect(screen.getByRole("region", { name: "Access of Bob Roy" })).not.toHaveAttribute("aria-busy"));
    });
  });

  describe("changing a direct role", () => {
    const open_ = async () => {
      await open("tab=check&who=person%3Abob");
      await screen.findByRole("article", { name: "Finance" });
    };

    it("shows the direct role in a select with the roles and No direct role, and names the other sources beside it", async () => {
      await open_();
      const select = within(card("Finance")).getByRole("combobox", { name: "Role of Bob Roy on workspace Finance" });
      expect(select).toHaveValue("");
      expect(within(select).getAllByRole("option").map((option) => option.textContent)).toEqual(["No direct role", "Viewer", "Editor", "Owner"]);
      expect(within(card("Finance")).getByText("Granted through group Finance team; a direct role adds to it")).toBeInTheDocument();
    });

    it("has no select on the organization-wide card, and no role select on any collection", async () => {
      await open_();
      expect(within(card("Organization-wide")).queryByRole("combobox", { name: /on workspace/ })).toBeNull();
      fireEvent.click(within(card("Organization-wide")).getByRole("button", { name: "Expand Organization-wide" }));
      fireEvent.click(screen.getByRole("switch", { name: "Show everything, including no access" }));
      await waitFor(() => expect(within(card("Organization-wide")).getAllByRole("listitem")).toHaveLength(2));
      expect(screen.queryByRole("combobox", { name: /on folder/ })).toBeNull();
      expect(within(card("Organization-wide")).queryByRole("combobox")).toBeNull();
    });

    it("sets a role with the call for the person, then reads the page again without losing it", async () => {
      await open_();
      const region = screen.getByRole("region", { name: "Access of Bob Roy" });
      const before = subjectCalls().length;
      fireEvent.change(within(card("Finance")).getByRole("combobox", { name: "Role of Bob Roy on workspace Finance" }), { target: { value: "editor" } });
      fireEvent.click(within(card("Finance")).getByRole("button", { name: "Save: Role of Bob Roy on workspace Finance" }));

      await waitFor(() => expect(writes()).toEqual([["/projects/p1/members", { method: "POST", body: JSON.stringify({ user_id: "bob", role: "editor" }) }]]));
      await waitFor(() => expect(subjectCalls().length).toBe(before + 1));
      expect(screen.getByRole("region", { name: "Access of Bob Roy" })).toBe(region);
      expect(screen.queryByRole("alert")).toBeNull();
      await waitFor(() => expect(apiRequest).toHaveBeenCalledWith("/org/access/matrix")); // and the overview counts are read again
    });

    it("only stages a choice: nothing is sent until Save, and Cancel puts the saved role back", async () => {
      await open_();
      const select = () => within(card("Finance")).getByRole("combobox", { name: "Role of Bob Roy on workspace Finance" });
      expect(within(card("Finance")).queryByRole("button", { name: /^Save: / })).toBeNull();
      fireEvent.change(select(), { target: { value: "editor" } });
      expect(select()).toHaveValue("editor");
      expect(within(card("Finance")).getByText("Unsaved change")).toBeInTheDocument();
      expect(writes()).toEqual([]);
      fireEvent.click(within(card("Finance")).getByRole("button", { name: "Cancel: Role of Bob Roy on workspace Finance" }));
      expect(select()).toHaveValue("");
      expect(within(card("Finance")).queryByText("Unsaved change")).toBeNull();
      expect(writes()).toEqual([]);
    });

    describe("with the two workspace roles the server lists now (Member and Owner)", () => {
      const twoRoles = () => { snapshot = { ...SNAPSHOT, roles: { project: [{ key: "member", label: "Member" }, { key: "owner", label: "Owner" }] } }; };
      const pickerName = "Role of Bob Roy on workspace Finance";

      it("offers Member and Owner (and the way to remove a direct role), nothing else", async () => {
        twoRoles();
        await open_();
        const select = within(card("Finance")).getByRole("combobox", { name: pickerName });
        expect(within(select).getAllByRole("option").map((option) => option.textContent)).toEqual(["No direct role", "Member", "Owner"]);
      });

      it("promotes with role owner and demotes with role member, posting {user_id, role} to the workspace's members", async () => {
        twoRoles();
        await open_();
        fireEvent.change(within(card("Finance")).getByRole("combobox", { name: pickerName }), { target: { value: "owner" } });
        fireEvent.click(within(card("Finance")).getByRole("button", { name: "Save: Role of Bob Roy on workspace Finance" }));
        await waitFor(() => expect(writes()).toEqual([["/projects/p1/members", { method: "POST", body: JSON.stringify({ user_id: "bob", role: "owner" }) }]]));
        cleanup();
        apiRequest.mockClear();
        subject = (params) => (params.get("id") === "bob" ? { ...BOB_RESULT, items: [{ ...BOB_RESULT.items[1], direct_role: "owner" }], total: 1 } : FIN_RESULT);
        await open_();
        fireEvent.change(within(card("Finance")).getByRole("combobox", { name: pickerName }), { target: { value: "member" } });
        fireEvent.click(within(card("Finance")).getByRole("button", { name: "Save: Role of Bob Roy on workspace Finance" }));
        await waitFor(() => expect(writes()).toEqual([["/projects/p1/members", { method: "POST", body: JSON.stringify({ user_id: "bob", role: "member" }) }]]));
      });
    });

    it("removes a direct role with No direct role", async () => {
      subject = (params) => (params.get("id") === "bob" ? { ...BOB_RESULT, items: [{ ...BOB_RESULT.items[1], direct_role: "viewer" }], total: 1 } : FIN_RESULT);
      await open("tab=check&who=person%3Abob");
      await screen.findByRole("article", { name: "Finance" });
      fireEvent.change(within(card("Finance")).getByRole("combobox", { name: "Role of Bob Roy on workspace Finance" }), { target: { value: "" } });
      fireEvent.click(within(card("Finance")).getByRole("button", { name: "Save: Role of Bob Roy on workspace Finance" }));
      await waitFor(() => expect(writes()).toEqual([["/projects/p1/members/bob", { method: "DELETE" }]]));
    });

    it("shows a collection as information only: no role select, and no call to the collection routes", async () => {
      await open("tab=check&who=group%3Afin");
      await screen.findByRole("article", { name: "Finance" });
      fireEvent.click(within(card("Finance")).getByRole("button", { name: "Expand Finance" }));
      expect(within(card("Finance")).getByText("Payroll")).toBeInTheDocument();
      expect(within(card("Finance")).queryByRole("combobox", { name: /collection/ })).toBeNull();
      // Only the workspace role has a select on the card.
      expect(within(card("Finance")).getAllByRole("combobox")).toHaveLength(1);
      expect(apiRequest.mock.calls.some(([path]) => String(path).startsWith("/rag/collections"))).toBe(false);
    });

    it("shows the server's reason in one alert and leaves the select as it was", async () => {
      onWrite = () => new ApiError("Only an owner of the workspace can do that.", 403);
      await open_();
      fireEvent.change(within(card("Finance")).getByRole("combobox", { name: "Role of Bob Roy on workspace Finance" }), { target: { value: "owner" } });
      fireEvent.click(within(card("Finance")).getByRole("button", { name: "Save: Role of Bob Roy on workspace Finance" }));
      expect(await screen.findByRole("alert")).toHaveTextContent("Could not change Bob Roy on Finance. Only an owner of the workspace can do that.");
      expect(screen.getAllByRole("alert")).toHaveLength(1);
      // The choice stays staged so it can be retried or cancelled.
      expect(within(card("Finance")).getByRole("combobox", { name: "Role of Bob Roy on workspace Finance" })).toHaveValue("owner");
      expect(within(card("Finance")).getByText("Unsaved change")).toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: "Dismiss notification" }));
      expect(screen.queryByRole("alert")).toBeNull();
    });
  });

  describe("one person or group at a time", () => {
    const ADA_RESULT: InspectorResult = {
      ...BOB_RESULT,
      subject: { kind: "person", id: "ada", name: "Ada Lovelace", email: "ada@example.com", org_role: "admin" },
      groups: [],
      summary: { workspaces_total: 2, workspaces_with_access: 2, collections_total: 4, collections_with_access: 4, groups: 0 },
      items: [
        BOB_RESULT.items[0],
        { ...BOB_RESULT.items[1], role: "editor", direct_role: "editor", can: ["read", "edit"], sources: [{ kind: "direct", label: null, role: "editor" }] }
      ]
    };
    const known: Record<string, InspectorResult> = { bob: BOB_RESULT, fin: FIN_RESULT, ada: ADA_RESULT };
    beforeEach(() => { subject = (params) => known[params.get("id") ?? ""] ?? new Error("unknown"); });

    it("ticking two people shows two cards, in the order picked, and unticking removes the card", async () => {
      await open("tab=check");
      openWho();
      tick(/Ada Lovelace/);
      await screen.findByRole("region", { name: "Access of Ada Lovelace" });
      tick(/Bob Roy/);
      await screen.findByRole("region", { name: "Access of Bob Roy" });
      expect(nav.get()).toBe("tab=check&who=person%3Aada&who=person%3Abob");
      expect(screen.getAllByRole("region", { name: /Access of/ }).map((card) => card.getAttribute("aria-label"))).toEqual(["Access of Ada Lovelace", "Access of Bob Roy"]);
      expect(screen.getByRole("dialog", { name: "Choose people and groups" })).toBeInTheDocument(); // stays open across ticks
      tick(/Ada Lovelace/);
      expect(nav.get()).toBe("tab=check&who=person%3Abob");
      expect(screen.queryByRole("region", { name: "Access of Ada Lovelace" })).toBeNull();
      expect(screen.queryByRole("table")).toBeNull(); // no side-by-side comparison
    });

    it("lets a card be removed with its own x, only while more than one is shown", async () => {
      await open("tab=check&who=person%3Abob");
      await screen.findByRole("region", { name: "Access of Bob Roy" });
      expect(screen.queryByRole("button", { name: /^Remove Bob Roy/ })).toBeNull();
      openWho();
      tick(/Ada Lovelace/);
      await screen.findByRole("region", { name: "Access of Ada Lovelace" });
      fireEvent.click(screen.getByRole("button", { name: "Remove Bob Roy from the list" }));
      expect(nav.get()).toBe("tab=check&who=person%3Aada");
      expect(screen.queryByRole("button", { name: /^Remove / })).toBeNull();
    });

    it("stops at five: the other people can no longer be ticked", async () => {
      await open("tab=check&who=person%3Abob&who=person%3Aada&who=group%3Afin&who=group%3Aops&who=person%3Acy");
      await screen.findByRole("region", { name: "Access of Bob Roy" });
      const popup = openWho();
      const unticked = within(popup).getAllByRole("checkbox").filter((box) => !(box as HTMLInputElement).checked);
      expect(unticked.length).toBeGreaterThan(0);
      for (const box of unticked) expect(box).toBeDisabled();
      expect(within(popup).getByText(/5 chosen/)).toBeInTheDocument();
    });

    it("asks only for the person added, and not again for the ones already shown", async () => {
      await open("tab=check&who=person%3Abob");
      await screen.findByRole("region", { name: "Access of Bob Roy" });
      expect(subjectCalls()).toHaveLength(1);
      openWho();
      tick(/Ada Lovelace/);
      await screen.findByRole("region", { name: "Access of Ada Lovelace" });
      expect(subjectCalls()).toHaveLength(2);
      expect(subjectCalls().at(-1)).toContain("id=ada");
    });

    it("loads the people of a link two at a time, never more", async () => {
      let inFlight = 0;
      let peak = 0;
      const release: Array<() => void> = [];
      apiRequest.mockImplementation(async (path: string) => {
        if (path.startsWith("/org/access/subject")) {
          inFlight += 1;
          peak = Math.max(peak, inFlight);
          await new Promise<void>((done) => release.push(done));
          inFlight -= 1;
          return known[new URLSearchParams(path.split("?")[1]).get("id") ?? ""] ?? BOB_RESULT;
        }
        if (path === "/org/access/matrix") return SNAPSHOT;
        if (path === "/org/members") return snapshot.people.map((person) => ({ user_id: person.id, name: person.name, email: person.email, role: person.org_role }));
        if (path === "/org/groups") return snapshot.groups.map((group) => ({ id: group.id, name: group.name, description: "" }));
        return undefined;
      });
      nav.set("tab=check&who=person%3Abob&who=person%3Aada&who=group%3Afin&who=group%3Aops&who=person%3Acy");
      render(<AccessOverviewPage />);
      await waitFor(() => expect(release).toHaveLength(2));
      expect(peak).toBe(2);
      while (release.length) { release.shift()!(); await new Promise((resolve) => setTimeout(resolve, 0)); }
      await waitFor(() => expect(apiRequest.mock.calls.filter(([path]) => String(path).startsWith("/org/access/subject"))).toHaveLength(5));
      expect(peak).toBe(2);
    });

    it("keeps each card's role select with Save, and a change calls only that person's endpoint", async () => {
      const sent: string[] = [];
      onWrite = (path) => { sent.push(path); return undefined; };
      await open("tab=check&who=person%3Abob&who=person%3Aada");
      const ada = await screen.findByRole("region", { name: "Access of Ada Lovelace" });
      await screen.findByRole("region", { name: "Access of Bob Roy" });
      const before = subjectCalls().length;
      fireEvent.change(within(ada).getByRole("combobox", { name: "Role of Ada Lovelace on workspace Finance" }), { target: { value: "owner" } });
      expect(sent).toEqual([]); // staged until Save
      fireEvent.click(within(ada).getByRole("button", { name: "Save: Role of Ada Lovelace on workspace Finance" }));
      await waitFor(() => expect(sent).toHaveLength(1));
      expect(sent[0]).toBe("/projects/p1/members");
      await waitFor(() => expect(subjectCalls().length).toBe(before + 1)); // only Ada is read again
      expect(subjectCalls().at(-1)).toContain("id=ada");
    });

    it("shows one subject for an old link with a single who", async () => {
      await open("tab=check&who=person%3Abob");
      expect(await screen.findByRole("region", { name: "Access of Bob Roy" })).toBeInTheDocument();
      expect(screen.getAllByRole("region", { name: /Access of/ })).toHaveLength(1);
      expect(whoButton()).toHaveTextContent("Bob Roy (person)");
    });

    it("never disables the person list while someone is loading", async () => {
      subject = () => new Promise<InspectorResult>(() => undefined) as unknown as InspectorResult;
      await open("tab=check&who=person%3Abob");
      expect(whoButton()).toBeEnabled();
      const popup = openWho();
      expect(within(popup).getByRole("checkbox", { name: /Ada Lovelace/ })).toBeEnabled();
    });

    it("shows a group and a person alike, one card each", async () => {
      await open("tab=check&who=group%3Afin");
      expect(await screen.findByRole("region", { name: "Access of Finance team" })).toBeInTheDocument();
      openWho();
      tick(/Ada Lovelace/);
      expect(await screen.findByRole("region", { name: "Access of Ada Lovelace" })).toBeInTheDocument();
      expect(screen.getByRole("region", { name: "Access of Finance team" })).toBeInTheDocument();
    });
  });

  it("shows the reason when the person or group cannot be found", async () => {
    subject = () => new ApiError("That person or group was not found.", 404);
    await open("tab=check&who=person%3Anobody");
    expect(await screen.findByRole("alert")).toHaveTextContent("That person or group was not found.");
    expect(screen.queryByRole("region", { name: /Access of/ })).toBeNull();
  });
});

describe("Check access while the access snapshot is slow", () => {
  const matrixCalls = () => apiRequest.mock.calls.filter(([path]) => path === "/org/access/matrix").length;
  const renderCheck = (search = "tab=check") => { nav.set(search); render(<AccessOverviewPage />); };

  it("lists people and groups from the member and group lists at once, and picking works while the snapshot is still loading", async () => {
    matrixAnswer = () => new Promise<AccessMatrixSnapshot>(() => undefined);
    renderCheck();
    const button = await screen.findByRole("button", { name: /^Person or group/ });
    expect(button).toBeEnabled();
    fireEvent.click(button);
    const popup = await screen.findByRole("dialog", { name: "Choose people and groups" });
    expect(within(within(popup).getByRole("list", { name: "People" })).getAllByRole("checkbox")).toHaveLength(4);
    expect(within(within(popup).getByRole("list", { name: "Groups" })).getAllByRole("checkbox")).toHaveLength(2);
    fireEvent.click(within(popup).getByRole("checkbox", { name: /Bob Roy/ }));
    expect(nav.get()).toBe("tab=check&who=person%3Abob");
    await screen.findByRole("region", { name: "Access of Bob Roy" });
    expect(apiRequest).toHaveBeenCalledWith(expect.stringContaining("/org/access/subject?kind=person&id=bob"));
  });

  it("says Loading workspaces… in the workspace selector until the snapshot arrives", async () => {
    matrixAnswer = () => new Promise<AccessMatrixSnapshot>(() => undefined);
    renderCheck();
    const trigger = await screen.findByRole("button", { name: /Workspaces/ });
    expect(trigger).toHaveTextContent("Loading workspaces…");
    expect(trigger).toBeDisabled();
  });

  it("keeps the picker usable when the snapshot fails, and shows the error", async () => {
    matrixAnswer = () => Promise.reject(new Error("The access matrix could not be read."));
    renderCheck();
    expect(await screen.findByText("The access matrix could not be read.")).toBeInTheDocument();
    const button = screen.getByRole("button", { name: /^Person or group/ });
    expect(button).toBeEnabled();
    fireEvent.click(button);
    expect(await screen.findByRole("checkbox", { name: /Bob Roy/ })).toBeInTheDocument();
  });

  it("does not ask for the snapshot again when someone is picked or cleared", async () => {
    renderCheck();
    const button = await screen.findByRole("button", { name: /^Person or group/ });
    await waitFor(() => expect(matrixCalls()).toBe(1));
    fireEvent.click(button);
    fireEvent.click(within(await screen.findByRole("dialog", { name: "Choose people and groups" })).getByRole("checkbox", { name: /Bob Roy/ }));
    await screen.findByRole("region", { name: "Access of Bob Roy" });
    fireEvent.click(screen.getByRole("button", { name: "Clear people and groups" }));
    expect(matrixCalls()).toBe(1);
  });

  it("waits for the snapshot only when it must name every workspace (Show everything with no workspace chosen)", async () => {
    matrixAnswer = () => new Promise<AccessMatrixSnapshot>(() => undefined);
    renderCheck("tab=check&who=person%3Abob&scope=selected");
    await screen.findByRole("button", { name: /^Person or group/ });
    await waitFor(() => expect(screen.getByRole("button", { name: /^Person or group/ })).toBeEnabled());
    expect(apiRequest).not.toHaveBeenCalledWith(expect.stringContaining("/org/access/subject"));
    expect(screen.queryByRole("region", { name: /Access of/ })).toBeNull();
  });

  it("ticks the person already chosen, and filters by typing", async () => {
    matrixAnswer = () => new Promise<AccessMatrixSnapshot>(() => undefined);
    renderCheck("tab=check&who=person%3Abob");
    const button = await screen.findByRole("button", { name: /^Person or group/ });
    fireEvent.click(button);
    const popup = await screen.findByRole("dialog", { name: "Choose people and groups" });
    expect(within(popup).getByRole("checkbox", { name: /Bob Roy/ })).toBeChecked();
    fireEvent.change(within(popup).getByRole("textbox", { name: "Search people and groups" }), { target: { value: "finance" } });
    expect(within(popup).getAllByRole("checkbox").map((box) => (box.closest("label") as HTMLElement).textContent)).toEqual(["Finance teamGroup"]);
  });
});
