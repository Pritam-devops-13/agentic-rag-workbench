import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { WorkspaceUserProvider } from "@/hooks/use-workspace-user";
import { ApiError } from "@/lib/api";
import type { PromptDetail, PromptOptions, PromptSummary, PromptVersion } from "@/lib/types";

import PromptsPage from "./prompts-page";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const summary = (over: Partial<PromptSummary>): PromptSummary => ({ name: "summary", description: "Summaries", version: 1, label: "v1", variables: ["text"], source: "organization", ...over });
const SUMMARY = summary({});
const QA = summary({ name: "qa", description: "Plain Q&A", variables: ["question"], source: "platform" });
const OPTIONS: PromptOptions = { limits: { template_chars: 20000, description_chars: 200, templates_per_organization: 100 } };
const live = (template: string): PromptVersion => ({ version: 1, label: "v1", production: true, staging: false, description: "", template, variables: [] });
const detailOf = (base: PromptSummary, over: Partial<PromptDetail> = {}): PromptDetail => ({ ...base, template: `Template of ${base.name}: {{ ${base.variables[0] ?? "x"} }}`, editable: base.source === "organization", versions: [live(`Template of ${base.name}`)], ...over });

let library: PromptSummary[];
function serve(over: (path: string, init?: RequestInit) => unknown = () => undefined) {
  apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
    const custom = over(path, init);
    if (custom instanceof Error) throw custom;
    if (custom !== undefined) return custom;
    if (path === "/prompts" && !init?.method) return library;
    if (path === "/prompts/options") return OPTIONS;
    const named = library.find((item) => path === `/prompts/${item.name}`);
    if (named && !init?.method) return detailOf(named);
    return undefined;
  });
}
function open(admin: boolean) {
  return render(
    <WorkspaceUserProvider user={{ workos_id: "u1", tenant_id: "org_1", role: admin ? "admin" : "member", features: { prompt_admin: admin } }}>
      <PromptsPage />
    </WorkspaceUserProvider>
  );
}
const pick = async (name: string) => { fireEvent.click(await screen.findByRole("button", { name: `Open ${name}` })); return screen.findByRole("article", { name: `Template ${name}` }); };
const menuOf = async (name: string) => { fireEvent.click(await screen.findByRole("button", { name: `More actions for ${name}` })); return screen.findByRole("menu", { name: `Actions for ${name}` }); };
const bodyOf = (call: unknown[]) => JSON.parse((call[1] as { body: string }).body);
const posted = (path: string) => apiRequest.mock.calls.find(([p, init]) => p === path && (init as RequestInit)?.method === "POST")!;

beforeEach(() => {
  apiRequest.mockReset();
  window.localStorage.clear();
  library = [SUMMARY, QA];
});
afterEach(cleanup);

describe("Prompts page", () => {
  it("lists the templates as cards with description, variables, version and source", async () => {
    library = [summary({ updated_at: "2026-10-01T00:00:00Z", variables: ["text", "style"] }), QA];
    serve();
    open(false);
    const cards = await screen.findByRole("list", { name: "Templates" });
    const mine = within(cards).getByRole("button", { name: "Open summary" }).closest("li")!;
    expect(within(mine).getByText("Summaries")).toBeInTheDocument();
    expect(within(mine).getByText("text")).toBeInTheDocument();
    expect(within(mine).getByText("style")).toBeInTheDocument();
    expect(within(mine).getByText(/^v1 · updated /)).toBeInTheDocument();
    expect(within(mine).getByText("Your organization")).toBeInTheDocument();
    const platform = within(cards).getByRole("button", { name: "Open qa" }).closest("li")!;
    expect(within(platform).getByText("v1")).toBeInTheDocument(); // no time from the API: just the version
    expect(within(platform).getByText("Platform")).toBeInTheDocument();
  });

  it("shows up to four variables and counts the rest, and says so when there is no description", async () => {
    library = [summary({ description: "", variables: ["a", "b", "c", "d", "e", "f"] })];
    serve();
    open(false);
    const card = (await screen.findByRole("button", { name: "Open summary" })).closest("li")!;
    expect(within(card).getByText("No description")).toBeInTheDocument();
    expect(within(card).getByText("d")).toBeInTheDocument();
    expect(within(card).queryByText("e")).toBeNull();
    expect(within(card).getByText("+2")).toBeInTheDocument();
  });

  it("filters by where a template comes from, with counts, and hides a group with no templates", async () => {
    library = [SUMMARY, QA, summary({ name: "zeta", source: "organization" })];
    serve();
    open(false);
    const chips = await screen.findByRole("group", { name: "Where the template comes from" });
    expect(within(chips).getByRole("button", { name: /^All/ })).toHaveTextContent("3");
    expect(within(chips).getByRole("button", { name: /^Platform/ })).toHaveTextContent("1");
    expect(within(chips).getByRole("button", { name: /^Your organization/ })).toHaveTextContent("2");
    fireEvent.click(within(chips).getByRole("button", { name: /^Platform/ }));
    expect(screen.getByRole("button", { name: "Open qa" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Open summary" })).toBeNull();
    cleanup();
    library = [SUMMARY, summary({ name: "zeta", source: "organization" })];
    serve();
    open(false);
    await screen.findByRole("button", { name: "Open summary" });
    expect(screen.queryByRole("group", { name: "Where the template comes from" })).toBeNull(); // only one group: nothing to choose
  });

  it("sorts by name, by most recently updated (those with no time last) and by most variables", async () => {
    library = [
      summary({ name: "bravo", variables: ["a"], updated_at: "2026-10-01T00:00:00Z" }),
      summary({ name: "alpha", variables: ["a", "b", "c"], updated_at: null }),
      summary({ name: "charlie", variables: ["a", "b"], updated_at: "2026-10-20T00:00:00Z" })
    ];
    serve();
    open(false);
    const order = () => within(screen.getByRole("list", { name: "Templates" })).getAllByRole("button", { name: /^Open / }).map((button) => button.getAttribute("aria-label"));
    await screen.findByRole("list", { name: "Templates" });
    expect(order()).toEqual(["Open alpha", "Open bravo", "Open charlie"]);
    fireEvent.change(screen.getByLabelText("Sort"), { target: { value: "updated" } });
    expect(order()).toEqual(["Open charlie", "Open bravo", "Open alpha"]);
    fireEvent.change(screen.getByLabelText("Sort"), { target: { value: "variables" } });
    expect(order()).toEqual(["Open alpha", "Open charlie", "Open bravo"]);
  });

  it("remembers the layout, the order and the group, and still works when the browser refuses to store them", async () => {
    serve();
    open(false);
    await screen.findByRole("list", { name: "Templates" });
    fireEvent.click(screen.getByRole("button", { name: "List view" }));
    fireEvent.change(screen.getByLabelText("Sort"), { target: { value: "variables" } });
    expect(JSON.parse(window.localStorage.getItem("prompt-library-prefs")!)).toMatchObject({ layout: "list", sort: "variables" });
    expect(screen.getByRole("list", { name: "Templates" })).toHaveClass("agent-cards--list");
    cleanup();
    serve();
    open(false);
    expect(await screen.findByRole("list", { name: "Templates" })).toHaveClass("agent-cards--list");
    expect(screen.getByLabelText("Sort")).toHaveValue("variables");
    cleanup();
    const refused = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("blocked"); });
    const unreadable = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("blocked"); });
    serve();
    open(false);
    expect(await screen.findByRole("list", { name: "Templates" })).toHaveClass("agent-cards--grid");
    fireEvent.click(screen.getByRole("button", { name: "List view" }));
    expect(screen.getByRole("list", { name: "Templates" })).toHaveClass("agent-cards--list");
    refused.mockRestore();
    unreadable.mockRestore();
  });

  it("offers a member only Open in the card menu", async () => {
    serve();
    open(false);
    const menu = await menuOf("summary");
    expect(within(menu).getAllByRole("menuitem").map((item) => item.textContent?.trim())).toEqual(["Open"]);
  });

  it("offers an administrator what suits the template: customize a platform one, version or delete their own", async () => {
    serve();
    open(true);
    const own = await menuOf("summary");
    expect(within(own).getAllByRole("menuitem").map((item) => item.textContent?.trim())).toEqual(["Open", "New version", "Delete"]);
    fireEvent.keyDown(own, { key: "Escape" });
    expect(screen.queryByRole("menu", { name: "Actions for summary" })).toBeNull();
    const platform = await menuOf("qa");
    expect(within(platform).getAllByRole("menuitem").map((item) => item.textContent?.trim())).toEqual(["Open", "Customize"]);
  });

  it("opens the confirmation to delete from the card menu, and deletes after the name is typed", async () => {
    serve((path, init) => {
      if (init?.method === "DELETE") { library = library.filter((item) => item.name !== "summary"); return { name: "summary", versions_deleted: 1, platform_template_now_used: false }; }
      return undefined;
    });
    open(true);
    fireEvent.click(within(await menuOf("summary")).getByRole("menuitem", { name: "Delete" }));
    fireEvent.change(await screen.findByLabelText(/Type summary/), { target: { value: "summary" } });
    fireEvent.click(screen.getByRole("button", { name: "Delete template" }));
    await screen.findByText("The template summary was deleted (1 version).");
    expect(apiRequest).toHaveBeenCalledWith("/prompts/summary?confirm=summary", { method: "DELETE" });
    expect(await screen.findByRole("list", { name: "Templates" })).toBeInTheDocument(); // back on the list
    expect(screen.queryByRole("button", { name: "Open summary" })).toBeNull();
  });

  it("opens the form to customize a platform template from the card menu", async () => {
    serve();
    open(true);
    fireEvent.click(within(await menuOf("qa")).getByRole("menuitem", { name: "Customize" }));
    expect(await screen.findByLabelText("Name")).toHaveValue("qa");
  });

  it("opens the form for a new version from the card menu", async () => {
    serve();
    open(true);
    fireEvent.click(within(await menuOf("summary")).getByRole("menuitem", { name: "New version" }));
    expect(await screen.findByLabelText("Template")).toHaveValue("Template of summary: {{ text }}");
  });

  it("opens a template full width and comes back to the list with the back link", async () => {
    serve();
    open(false);
    await pick("summary");
    expect(screen.queryByRole("list", { name: "Templates" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Back to templates" }));
    expect(await screen.findByRole("list", { name: "Templates" })).toBeInTheDocument();
    expect(screen.queryByRole("article", { name: "Template summary" })).toBeNull();
  });

  it("lets a member read a template and its versions, and offers nothing to change", async () => {
    serve();
    open(false);
    const article = await pick("summary");
    expect(within(article).getByText(/Template of summary/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New template" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New version" })).not.toBeInTheDocument();
    expect(screen.getByText("Administrators can create and change templates.")).toBeInTheDocument();
  });

  it("lets an administrator write a template, which then shows as live", async () => {
    serve((path, init) => {
      if (path === "/prompts" && init?.method === "POST") { library = [...library, summary({ name: "release_notes", description: "Notes", variables: ["change"] })]; return detailOf(library.at(-1)!); }
      return undefined;
    });
    open(true);
    fireEvent.click(await screen.findByRole("button", { name: "New template" }));
    fireEvent.change(await screen.findByLabelText("Name"), { target: { value: "release_notes" } });
    fireEvent.change(screen.getByLabelText("Description"), { target: { value: "Notes" } });
    fireEvent.change(screen.getByLabelText("Template"), { target: { value: "Notes for {{ change }}." } });
    fireEvent.click(screen.getByRole("button", { name: "Create template" }));
    await screen.findByText("The template release_notes was created and is live.");
    expect(bodyOf(posted("/prompts"))).toEqual({ name: "release_notes", template: "Notes for {{ change }}.", description: "Notes" });
    expect(await screen.findByRole("article", { name: "Template release_notes" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Back to templates" }));
    expect(await screen.findByRole("button", { name: "Open release_notes" })).toBeInTheDocument();
  });

  it("shows the server's reason and keeps the form when the template is refused", async () => {
    serve((path, init) => (path === "/prompts" && init?.method === "POST" ? new ApiError("Template syntax error on line 1: unexpected end of template.", 422) : undefined));
    open(true);
    fireEvent.click(await screen.findByRole("button", { name: "New template" }));
    fireEvent.change(await screen.findByLabelText("Name"), { target: { value: "broken" } });
    fireEvent.change(screen.getByLabelText("Template"), { target: { value: "{% if %}" } });
    fireEvent.click(screen.getByRole("button", { name: "Create template" }));
    expect(await screen.findByText("Template syntax error on line 1: unexpected end of template.")).toBeInTheDocument();
    expect(screen.getByLabelText("Template")).toHaveValue("{% if %}");
  });

  it("adds a version from the template as it is, then shows it on staging with what it changes", async () => {
    const staged = detailOf(SUMMARY, { versions: [live("Template of summary: {{ text }}"), { version: 2, label: "v2", production: false, staging: true, description: "", template: "Brief: {{ text }}", variables: ["text"] }] });
    serve((path, init) => (path === "/prompts/summary/versions" && init?.method === "POST" ? staged : undefined));
    open(true);
    await pick("summary");
    fireEvent.click(screen.getByRole("button", { name: "New version" }));
    const template = await screen.findByLabelText("Template");
    expect(template).toHaveValue("Template of summary: {{ text }}");
    fireEvent.change(template, { target: { value: "Brief: {{ text }}" } });
    fireEvent.click(screen.getByRole("button", { name: "Add version" }));
    await screen.findByText("Version 2 was added to staging. Nothing uses it until you promote it.");
    expect(bodyOf(posted("/prompts/summary/versions"))).toMatchObject({ template: "Brief: {{ text }}" });
    expect(await screen.findByRole("heading", { name: "v2 (staging)" })).toBeInTheDocument();
    expect(screen.getByLabelText("Changes from v1 to v2")).toBeInTheDocument();
  });

  it("promotes a version only after it is confirmed", async () => {
    const withStaging = detailOf(SUMMARY, { versions: [live("one"), { version: 2, label: "v2", production: false, staging: true, description: "", template: "two", variables: [] }] });
    serve((path, init) => {
      if (path === "/prompts/summary" && !init?.method) return withStaging;
      if (path === "/prompts/summary/promote") return { ...withStaging, version: 2, label: "v2", versions: [{ ...live("one"), production: false }, { ...withStaging.versions[1], production: true, staging: false }] };
      return undefined;
    });
    open(true);
    await pick("summary");
    fireEvent.click(await screen.findByRole("button", { name: "Promote version 2" }));
    expect(apiRequest.mock.calls.some(([path]) => path === "/prompts/summary/promote")).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Make v2 live" }));
    await screen.findByText("Version 2 of summary is now live.");
    expect(bodyOf(posted("/prompts/summary/promote"))).toEqual({ version: 2 });
  });

  it("previews the version on show with the values typed", async () => {
    serve((path, init) => (path === "/prompts/summary/preview" && init?.method === "POST" ? { rendered_prompt: "Template of summary: Alice", variables: ["text"], missing: [] } : undefined));
    open(true);
    await pick("summary");
    const preview = await screen.findByRole("region", { name: "Preview summary" });
    expect(within(preview).queryByLabelText("text")).not.toBeInTheDocument(); // the stored text names no variable the form could find
    fireEvent.click(within(preview).getByRole("button", { name: "Preview" }));
    expect(await screen.findByLabelText("Rendered text")).toHaveTextContent("Template of summary: Alice");
    expect(bodyOf(posted("/prompts/summary/preview"))).toEqual({ variables: {}, version: 1 });
  });

  it("deletes a template after its name is typed, and then goes back to the list", async () => {
    serve((path, init) => {
      if (init?.method === "DELETE") { library = library.filter((item) => item.name !== "summary"); return { name: "summary", versions_deleted: 1, platform_template_now_used: false }; }
      return undefined;
    });
    open(true);
    await pick("summary");
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    fireEvent.change(screen.getByLabelText(/Type summary/), { target: { value: "summary" } });
    fireEvent.click(screen.getByRole("button", { name: "Delete template" }));
    await screen.findByText("The template summary was deleted (1 version).");
    expect(apiRequest).toHaveBeenCalledWith("/prompts/summary?confirm=summary", { method: "DELETE" });
    expect(await screen.findByRole("list", { name: "Templates" })).toBeInTheDocument();
  });

  it("lets an administrator customize a platform template, keeping its name", async () => {
    serve((path, init) => (path === "/prompts" && init?.method === "POST" ? detailOf({ ...QA, source: "organization" }) : undefined));
    open(true);
    await pick("qa");
    fireEvent.click(screen.getByRole("button", { name: "Customize" }));
    expect(await screen.findByLabelText("Name")).toHaveValue("qa");
    expect(screen.getByLabelText("Template")).toHaveValue("Template of qa: {{ question }}");
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(bodyOf(posted("/prompts"))).toMatchObject({ name: "qa" }));
  });

  it("narrows the cards by name, description or variable name, and clears the filters", async () => {
    serve();
    open(false);
    await screen.findByRole("button", { name: "Open summary" });
    fireEvent.change(screen.getByLabelText("Search templates"), { target: { value: "q&a" } });
    expect(screen.queryByRole("button", { name: "Open summary" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Open qa" })).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Search templates"), { target: { value: "question" } }); // a variable name
    expect(screen.getByRole("button", { name: "Open qa" })).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Search templates"), { target: { value: "zzz" } });
    expect(screen.getByText("No template matches.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(screen.getByRole("button", { name: "Open summary" })).toBeInTheDocument();
    expect(screen.getByLabelText("Search templates")).toHaveValue("");
  });

  it("says why when the templates could not be loaded, and when one could not be opened", async () => {
    serve((path) => (path === "/prompts" ? new ApiError("The registry is unreachable.", 503) : undefined));
    open(false);
    expect(await screen.findByText("The registry is unreachable.")).toBeInTheDocument();
    cleanup();
    library = [SUMMARY];
    serve((path) => (path === "/prompts/summary" ? new ApiError("Unknown template.", 404) : undefined));
    open(false);
    fireEvent.click(await screen.findByRole("button", { name: "Open summary" }));
    expect(await screen.findByText("Unknown template.")).toBeInTheDocument();
  });

  it("invites an administrator to write the first template in an empty library", async () => {
    library = [];
    serve();
    open(true);
    expect(await screen.findByText("No templates yet")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "New template" })).toBeInTheDocument();
    expect(screen.queryByText("Choose a template")).toBeNull();
  });

  it("tells a member an empty library has nothing to write yet", async () => {
    library = [];
    serve();
    open(false);
    expect(await screen.findByText("No templates yet")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New template" })).toBeNull();
  });
});
