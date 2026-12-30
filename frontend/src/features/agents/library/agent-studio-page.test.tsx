import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { WorkspaceUserProvider } from "@/hooks/use-workspace-user";
import { ApiError } from "@/lib/api";
import type { AgentOptions, RegistryAgent, RegistryAgentDetail } from "@/lib/types";

import AgentStudioPage from "./agent-studio-page";

const push = vi.fn();
const replace = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push, replace }), usePathname: () => "/app/agents/library/billing" }));

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const agent = (over: Partial<RegistryAgent>): RegistryAgent => ({ name: "billing", description: "Answers questions about billing", version: 1, handoff_mode: "none", handoffs: [], tools: ["calculator"], model: null, source: "organization", model_id: null, ...over });
const BILLING = agent({ project_id: "p1", project_name: "Finance" });
const FRONT = agent({ name: "front", description: "Front desk that routes questions", handoff_mode: "model", handoffs: ["billing"] });
const SUPPORT = agent({ name: "support", description: "Platform support agent", source: "platform", tools: [] });
const OPTIONS: AgentOptions = { tools: [{ name: "calculator", description: "Does arithmetic" }, { name: "date", description: "Today's date" }], models: ["local-model", "big-model"], limits: { max_steps: 10, instructions_chars: 8000, agents_per_organization: 50 } };
const SPACES = [{ id: "p1", name: "Finance", description: "", collection_count: 1, can: { edit: true, manage: true } }, { id: "p2", name: "People", description: "", collection_count: 0, can: { edit: true, manage: true } }];
const ONE = [{ version: 1, production: true, staging: false }];
const STAGED = [{ version: 1, production: true, staging: false }, { version: 2, production: false, staging: true }];
const detailOf = (base: RegistryAgent, over: Partial<RegistryAgentDetail> = {}): RegistryAgentDetail => ({ ...base, instructions: `You are ${base.name}.`, max_steps: 4, editable: base.source === "organization", warnings: [], versions: base.source === "organization" ? ONE : [], ...over });

let library: RegistryAgent[];
function serve(over: (path: string, init?: RequestInit) => unknown = () => undefined) {
  apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
    const custom = over(path, init);
    if (custom instanceof Error) throw custom;
    if (custom !== undefined) return custom;
    if (path === "/agents" && !init?.method) return library;
    if (path === "/agents/options") return OPTIONS;
    if (path === "/projects") return SPACES;
    const named = library.find((item) => path === `/agents/${item.name}`);
    if (named && !init?.method) return detailOf(named);
    return undefined;
  });
}

function open(props: { name?: string; from?: string }, admin: boolean) {
  return render(
    <WorkspaceUserProvider user={{ workos_id: "u1", tenant_id: "org_1", role: admin ? "admin" : "member", features: { agent_admin: admin } }}>
      <AgentStudioPage {...props} />
    </WorkspaceUserProvider>
  );
}
const tab = (name: string) => fireEvent.click(screen.getByRole("tab", { name: new RegExp(name) }));
const type = (label: string | RegExp, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const bodyOf = (call: unknown[]) => JSON.parse((call[1] as { body: string }).body);
const callTo = (path: string, method = "POST") => apiRequest.mock.calls.find(([p, init]) => p === path && (init as RequestInit | undefined)?.method === method);
const saveButton = (label = "Save as new version") => screen.getByRole("button", { name: label });
const inWorkspace = async (id = "p1") => {
  const select = await screen.findByLabelText("Workspace");
  await waitFor(() => expect(within(select).getAllByRole("option")).toHaveLength(3));
  fireEvent.change(select, { target: { value: id } });
};
const at = (search: string) => window.history.replaceState(null, "", `/app/agents/new${search}`);

beforeEach(() => {
  apiRequest.mockReset();
  push.mockReset();
  replace.mockReset();
  library = [BILLING, FRONT, SUPPORT];
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); window.history.replaceState(null, "", "/"); });

describe("Agent studio: an existing agent", () => {
  it("shows the agent's name, state and breadcrumb, with its settings grouped in tabs", async () => {
    serve();
    open({ name: "billing" }, true);
    expect(await screen.findByRole("heading", { name: "billing" })).toBeInTheDocument();
    const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(crumbs).getByRole("link", { name: "Agents" })).toHaveAttribute("href", "/app/agents");
    expect(within(crumbs).getByRole("link", { name: "Agent library" })).toHaveAttribute("href", "/app/agents/library");
    expect(within(crumbs).getByText("billing")).toHaveAttribute("aria-current", "page");
    expect(screen.getAllByText(/^Live v/)).toHaveLength(1);
    expect(screen.queryByText("Built-in")).toBeNull();
    expect(screen.queryByText("Workspace: Finance")).toBeNull();
    expect(within(screen.getByRole("tablist", { name: "Agent settings" })).getAllByRole("tab").map((item) => item.textContent)).toEqual(["Overview", "Instructions", "Tools1", "Advanced", "Guardrails"]);
    // Overview: identity
    expect(screen.getByLabelText("Name")).toHaveValue("billing");
    expect(screen.getByLabelText("Name")).toHaveAttribute("readonly");
    expect(screen.getByLabelText("Workspace")).toHaveValue("Finance");
    expect(screen.getByLabelText("Description")).toHaveValue("Answers questions about billing");
    tab("Instructions");
    expect(screen.getByLabelText("Instructions")).toHaveValue("You are billing.");
    tab("Tools");
    expect(screen.getByLabelText(/calculator/)).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /Answers on its own/ })).toBeChecked();
    tab("Advanced");
    expect(screen.getByLabelText("Model")).toBeInTheDocument();
    expect(screen.getByLabelText("Max steps")).toHaveValue(4);
    expect(screen.getByLabelText("Max tokens")).toHaveValue(null);
    expect(screen.getByLabelText("Top P")).toBeInTheDocument();
    expect(screen.getByLabelText("Temperature")).toBeInTheDocument();
  });

  it("counts the tools on the Tools tab", async () => {
    library = [agent({ project_id: "p1", tools: ["calculator", "date"] })];
    serve((path) => (path === "/agents/billing" ? detailOf(library[0]) : undefined));
    open({ name: "billing" }, true);
    expect(await screen.findByRole("tab", { name: /Tools/ })).toHaveTextContent("Tools2");
  });

  it("starts clean: nothing to save, Discard and Save off", async () => {
    serve();
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    expect(screen.getByText("No changes")).toBeInTheDocument();
    expect(saveButton()).toBeDisabled();
    expect(screen.getByRole("button", { name: "Discard" })).toBeDisabled();
    expect(screen.queryByText("Unsaved changes", { selector: ".document-state" })).toBeNull();
  });

  it("says 'Unsaved changes' once something changes, and Discard puts it back", async () => {
    serve();
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    tab("Instructions");
    type("Instructions", "You are billing, but brief.");
    expect(screen.getByText("Unsaved changes")).toBeInTheDocument();
    expect(saveButton()).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: "Discard" }));
    expect(screen.getByLabelText("Instructions")).toHaveValue("You are billing.");
    expect(screen.getByText("No changes")).toBeInTheDocument();
  });

  it("adds a version from the live one, says it waits on staging, and offers it in the playground", async () => {
    const staged = detailOf(BILLING, { versions: STAGED });
    serve((path, init) => (path === "/agents/billing/versions" && init?.method === "POST" ? staged : undefined));
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    tab("Instructions");
    type("Instructions", "You are billing, but brief.");
    fireEvent.click(saveButton());
    await screen.findByText("Version 2 was added to staging. It runs for nobody until you promote it.");
    expect(bodyOf(callTo("/agents/billing/versions")!)).toMatchObject({ instructions: "You are billing, but brief.", handoff_mode: "none", max_tokens: null, top_p: null, temperature: null });
    await waitFor(() => expect(screen.getByLabelText("Version to run")).toHaveValue("staging"));
    expect(screen.getByText("No changes")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Promote to live" })).toBeInTheDocument();
    expect(screen.getByText("Staging v2")).toBeInTheDocument();
  });

  it("sends the generation settings, and an emptied box as null", async () => {
    serve((path, init) => (path === "/agents/billing/versions" && init?.method === "POST" ? detailOf(BILLING, { versions: STAGED }) : undefined));
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    tab("Advanced");
    type("Max tokens", "512");
    type("Top P", "0.9");
    type("Temperature", "0.3");
    fireEvent.click(saveButton());
    await waitFor(() => expect(callTo("/agents/billing/versions")).toBeDefined());
    expect(bodyOf(callTo("/agents/billing/versions")!)).toMatchObject({ max_tokens: 512, top_p: 0.9, temperature: 0.3 });
  });

  it("resets the generation settings to their defaults", async () => {
    serve((path) => (path === "/agents/billing" ? detailOf(BILLING, { max_tokens: 256, top_p: 0.5, temperature: 1 }) : undefined));
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    tab("Advanced");
    expect(screen.getByLabelText("Max tokens")).toHaveValue(256);
    fireEvent.click(screen.getByRole("button", { name: "Reset to defaults" }));
    expect(screen.getByLabelText("Max tokens")).toHaveValue(null);
    expect(screen.getByLabelText("Top P")).toHaveValue(null);
    expect(screen.getByLabelText("Temperature")).toHaveValue(null);
    expect(screen.getByRole("button", { name: "Reset to defaults" })).toBeDisabled();
  });

  it("points at what is wrong beside the field, in a summary at the top, and keeps Save off", async () => {
    serve();
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    type("Description", "short");
    expect(screen.getByText(/Describe what it is for in 10 to 500 characters/)).toBeInTheDocument();
    const summary = screen.getByRole("group", { name: "Problems to fix" });
    expect(within(summary).getByText("One thing needs attention before this can be saved:")).toBeInTheDocument();
    expect(within(summary).getByRole("button", { name: "Description" })).toBeInTheDocument();
    expect(saveButton()).toBeDisabled();
    expect(callTo("/agents/billing/versions")).toBeUndefined();
  });

  it("takes the person to the tab and field a summary item names", async () => {
    serve();
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    tab("Instructions");
    type("Instructions", "   ");
    tab("Overview");
    fireEvent.click(within(screen.getByRole("group", { name: "Problems to fix" })).getByRole("button", { name: "Instructions" }));
    await waitFor(() => expect(screen.getByLabelText("Instructions")).toHaveFocus());
    expect(screen.getByText("Write the instructions the agent follows.")).toBeInTheDocument();
  });

  it("refuses generation settings out of range, beside the field", async () => {
    serve();
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    tab("Advanced");
    type("Max tokens", "0");
    type("Top P", "1.5");
    type("Temperature", "3");
    expect(screen.getByText(/Use a whole number from 1 to 32,768/)).toBeInTheDocument();
    expect(screen.getByText("Use a number above 0 and up to 1, or leave it empty.")).toBeInTheDocument();
    expect(screen.getByText("Use a number from 0 to 2, or leave it empty.")).toBeInTheDocument();
    expect(saveButton()).toBeDisabled();
  });

  it("needs a target when it may hand off, offers the other agents, and never itself", async () => {
    serve();
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    tab("Tools");
    fireEvent.click(screen.getByRole("radio", { name: /May hand off/ }));
    const targets = screen.getByRole("group", { name: "May hand off to" });
    expect(within(targets).getByLabelText(/front/)).toBeInTheDocument();
    expect(within(targets).getByLabelText(/support/)).toBeInTheDocument();
    expect(within(targets).queryByLabelText(/billing/)).toBeNull();
    expect(screen.getByRole("group", { name: "Problems to fix" })).toHaveTextContent("Hand-offs");
    expect(saveButton()).toBeDisabled();
    fireEvent.click(within(targets).getByLabelText(/front/));
    expect(saveButton()).toBeEnabled();
  });

  it("lets an agent that always hands off name only one target, and sends none once it stops handing off", async () => {
    serve((path, init) => (path === "/agents/billing/versions" && init?.method === "POST" ? detailOf(BILLING, { versions: STAGED }) : undefined));
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    tab("Tools");
    fireEvent.click(screen.getByRole("radio", { name: /Always hands off/ }));
    const targets = screen.getByRole("group", { name: "Hands off to" });
    fireEvent.click(within(targets).getByLabelText(/front/));
    fireEvent.click(within(targets).getByLabelText(/support/));
    expect(within(targets).getByLabelText(/support/)).toBeChecked();
    expect(within(targets).getByLabelText(/front/)).not.toBeChecked();
    fireEvent.click(screen.getByRole("radio", { name: /Answers on its own/ }));
    tab("Overview");
    type("Description", "Answers questions about billing, briefly");
    fireEvent.click(saveButton());
    await waitFor(() => expect(callTo("/agents/billing/versions")).toBeDefined());
    expect(bodyOf(callTo("/agents/billing/versions")!)).toMatchObject({ handoff_mode: "none", handoffs: [] });
  });

  it("keeps a model that is no longer offered visible, and says why there are no tools when the options could not be loaded", async () => {
    serve((path) => (path === "/agents/options" ? new ApiError("down", 500) : path === "/agents/billing" ? detailOf(BILLING, { model: "retired-model" }) : undefined));
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    tab("Advanced");
    expect(screen.getByRole("option", { name: "retired-model (not available now)" })).toBeInTheDocument();
    tab("Tools");
    expect(screen.getByText("The list of tools could not be loaded, so none can be chosen now.")).toBeInTheDocument();
  });

  it("shows the server's reason when a version is refused, and keeps the form", async () => {
    serve((path, init) => (path === "/agents/billing/versions" && init?.method === "POST" ? new ApiError("Too many versions.", 409) : undefined));
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    tab("Instructions");
    type("Instructions", "Changed.");
    fireEvent.click(saveButton());
    expect(await screen.findByText("Too many versions.")).toBeInTheDocument();
    expect(screen.getByLabelText("Instructions")).toHaveValue("Changed.");
    expect(screen.getAllByText("Unsaved changes").length).toBeGreaterThan(0);
  });

  it("warns before the browser leaves with unsaved changes, and not when clean", async () => {
    serve();
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    const clean = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(clean);
    expect(clean.defaultPrevented).toBe(false);
    tab("Instructions");
    type("Instructions", "Changed.");
    const dirty = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(dirty);
    expect(dirty.defaultPrevented).toBe(true);
  });

  it("asks before the way back to the library discards unsaved changes", async () => {
    serve();
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    const back = screen.getByRole("link", { name: "Agent library" });
    expect(fireEvent.click(back)).toBe(true); // clean: no question
    tab("Instructions");
    type("Instructions", "Changed.");
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    expect(fireEvent.click(back)).toBe(false); // refused: the click is cancelled
    expect(confirm).toHaveBeenCalledWith("Discard your unsaved changes?");
    confirm.mockReturnValue(true);
    expect(fireEvent.click(back)).toBe(true);
  });

  it("promotes the staging version only after it is confirmed", async () => {
    const withStaging = detailOf(BILLING, { versions: STAGED });
    serve((path, init) => {
      if (path === "/agents/billing" && !init?.method) return withStaging;
      if (path === "/agents/billing/promote") return { ...withStaging, version: 2, versions: [{ version: 1, production: false, staging: false }, { version: 2, production: true, staging: false }] };
      return undefined;
    });
    open({ name: "billing" }, true);
    fireEvent.click(await screen.findByRole("button", { name: "Promote to live" }));
    expect(callTo("/agents/billing/promote")).toBeUndefined();
    expect(screen.getByText("Not evaluated yet. You can still make it live.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Make v2 live" }));
    await screen.findByText("Version 2 of billing is now live.");
    expect(bodyOf(callTo("/agents/billing/promote")!)).toEqual({ version: 2 });
  });

  describe("when the server's evaluation gate would refuse the staging version", () => {
    const REFUSED_STAGING = [{ version: 1, production: true, staging: false }, { version: 2, production: false, staging: true, gate: { passed: false, reasons: ["It has not been evaluated."] } }];
    const LIVE_AFTER = [{ version: 1, production: false, staging: false }, { version: 2, production: true, staging: false }];

    it("asks why before it goes live, and sends the reason with the version", async () => {
      const gated = detailOf(BILLING, { versions: REFUSED_STAGING, promotion_gate: "require_eval" });
      serve((path, init) => {
        if (path === "/agents/billing" && !init?.method) return gated;
        if (path === "/agents/billing/promote") return { ...gated, version: 2, versions: LIVE_AFTER };
        return undefined;
      });
      open({ name: "billing" }, true);
      fireEvent.click(await screen.findByRole("button", { name: "Promote to live" }));
      expect(screen.getByText("It has not been evaluated.")).toBeInTheDocument();
      expect(screen.queryByText("Not evaluated yet. You can still make it live.")).toBeNull();
      const go = screen.getByRole("button", { name: "Make v2 live anyway" });
      expect(go).toBeDisabled();
      fireEvent.click(go);
      expect(callTo("/agents/billing/promote")).toBeUndefined(); // a disabled button sends nothing
      fireEvent.change(screen.getByLabelText(/Why make it live anyway/), { target: { value: " Needed for the launch tomorrow. " } });
      fireEvent.click(screen.getByRole("button", { name: "Make v2 live anyway" }));
      await screen.findByText("Version 2 of billing is now live. Your reason is recorded on the version.");
      expect(bodyOf(callTo("/agents/billing/promote")!)).toEqual({ version: 2, override_reason: "Needed for the launch tomorrow." });
    });

    it("shows the reasons it was refused for, and then asks for a reason, when the gate was not known yet", async () => {
      // The screen loaded before the evaluation went out of date: it offers a plain promotion, the server refuses, and the agent
      // is fetched again so the next try shows the gate.
      const plain = detailOf(BILLING, { versions: STAGED, promotion_gate: "require_eval" });
      const refreshed = detailOf(BILLING, { versions: REFUSED_STAGING, promotion_gate: "require_eval" });
      let fetched = 0;
      serve((path, init) => {
        if (path === "/agents/billing" && !init?.method) return ++fetched === 1 ? plain : refreshed;
        if (path === "/agents/billing/promote") return new ApiError("Version 2 cannot be promoted yet: It has not been evaluated.", 409);
        return undefined;
      });
      open({ name: "billing" }, true);
      fireEvent.click(await screen.findByRole("button", { name: "Promote to live" }));
      fireEvent.click(screen.getByRole("button", { name: "Make v2 live" }));
      await screen.findByText("Version 2 cannot be promoted yet: It has not been evaluated.");
      expect(bodyOf(callTo("/agents/billing/promote")!)).toEqual({ version: 2 });
      fireEvent.click(await screen.findByRole("button", { name: "Promote to live" }));
      expect(await screen.findByLabelText(/Why make it live anyway/)).toBeInTheDocument();
    });

    it("sends no reason for a version that passes the gate", async () => {
      const passing = detailOf(BILLING, { versions: [STAGED[0], { ...STAGED[1], gate: { passed: true, reasons: [] } }], promotion_gate: "require_eval" });
      serve((path, init) => {
        if (path === "/agents/billing" && !init?.method) return passing;
        if (path === "/agents/billing/promote") return { ...passing, version: 2, versions: LIVE_AFTER };
        return undefined;
      });
      open({ name: "billing" }, true);
      fireEvent.click(await screen.findByRole("button", { name: "Promote to live" }));
      expect(screen.queryByLabelText(/Why make it live anyway/)).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "Make v2 live" }));
      await screen.findByText("Version 2 of billing is now live.");
      expect(bodyOf(callTo("/agents/billing/promote")!)).toEqual({ version: 2 });
    });

    it("also asks in the version history, and sends the same", async () => {
      const gated = detailOf(BILLING, { versions: REFUSED_STAGING, promotion_gate: "require_eval" });
      serve((path, init) => {
        if (path === "/agents/billing" && !init?.method) return gated;
        if (path === "/agents/billing/promote") return { ...gated, version: 2, versions: LIVE_AFTER };
        return undefined;
      });
      open({ name: "billing" }, true);
      fireEvent.click(await screen.findByRole("button", { name: "Version history" }));
      const versions = await screen.findByRole("region", { name: "Versions of billing" });
      fireEvent.click(within(versions).getByRole("button", { name: "Promote version 2" }));
      fireEvent.change(within(versions).getByLabelText(/Why make it live anyway/), { target: { value: "The old version is wrong about refunds." } });
      fireEvent.click(within(versions).getByRole("button", { name: "Make v2 live anyway" }));
      await screen.findByText("Version 2 of billing is now live. Your reason is recorded on the version.");
      expect(bodyOf(callTo("/agents/billing/promote")!)).toEqual({ version: 2, override_reason: "The old version is wrong about refunds." });
    });
  });

  it("can back out of promoting, and offers no promotion while nothing waits on staging", async () => {
    serve((path) => (path === "/agents/billing" ? detailOf(BILLING, { versions: STAGED }) : undefined));
    const view = open({ name: "billing" }, true);
    fireEvent.click(await screen.findByRole("button", { name: "Promote to live" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.getByRole("button", { name: "Promote to live" })).toBeInTheDocument();
    view.unmount();
    serve();
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    expect(screen.queryByRole("button", { name: "Promote to live" })).toBeNull();
  });

  it("opens the version history, where a version can be promoted or rolled back", async () => {
    serve((path) => (path === "/agents/billing" ? detailOf(BILLING, { versions: STAGED }) : undefined));
    open({ name: "billing" }, true);
    const button = await screen.findByRole("button", { name: "Version history" });
    expect(screen.queryByRole("region", { name: "Versions of billing" })).toBeNull();
    fireEvent.click(button);
    const versions = await screen.findByRole("region", { name: "Versions of billing" });
    expect(within(versions).getByRole("button", { name: "Promote version 2" })).toBeInTheDocument();
    fireEvent.click(within(versions).getByRole("button", { name: "Try version 2" }));
    expect(screen.getByLabelText("Version to run")).toHaveValue("2");
  });

  it("deletes the agent after its name is typed, then goes back to the library", async () => {
    serve((path, init) => (init?.method === "DELETE" ? { name: "billing", versions_deleted: 1, referenced_by: ["front"], platform_agent_now_used: false } : undefined));
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(screen.getByRole("button", { name: "Delete agent" })).toBeDisabled();
    fireEvent.change(screen.getByLabelText(/Type billing/), { target: { value: "billing" } });
    fireEvent.click(screen.getByRole("button", { name: "Delete agent" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/app/agents/library"));
    expect(apiRequest).toHaveBeenCalledWith("/agents/billing?confirm=billing", { method: "DELETE" });
  });

  it("can back out of deleting", async () => {
    serve();
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.getByRole("button", { name: "Delete" })).toBeInTheDocument();
    expect(apiRequest.mock.calls.some(([, init]) => (init as RequestInit | undefined)?.method === "DELETE")).toBe(false);
  });

  it("says when the agent could not be opened, and tries again", async () => {
    let fail = true;
    serve((path) => (path === "/agents/billing" && fail ? new ApiError("The agent could not be loaded.", 500) : undefined));
    open({ name: "billing" }, true);
    expect(await screen.findByText("The agent could not be loaded.")).toBeInTheDocument();
    fail = false;
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("heading", { name: "billing" })).toBeInTheDocument();
  });
});

describe("Agent studio: the test playground", () => {
  it("runs the saved agent for real, saves nothing to the history, and shows the model, tokens and time", async () => {
    serve((path) => (path === "/chat/agent" ? { final_answer: "144", trace: [], model: "m", total_tokens: 5, latency_s: 1.2, agent: "billing", agent_chain: ["billing"], agent_versions: { billing: 1 } } : undefined));
    open({ name: "billing" }, false);
    await screen.findByRole("heading", { name: "billing" });
    expect(screen.getByText("Trying an agent is not saved to your conversation history.")).toBeInTheDocument();
    type("Question", "12 * 12?");
    fireEvent.click(screen.getByRole("button", { name: "Run" }));
    await screen.findByText("144");
    expect(bodyOf(callTo("/chat/agent")!)).toEqual({ question: "12 * 12?", agent: "billing", save_history: false });
    expect(screen.getByText(/m · 5 tokens · 1.2s/)).toBeInTheDocument();
  });

  it("shows the saved version's configuration read-only, with 'default' for what is not set", async () => {
    serve((path) => (path === "/agents/billing" ? detailOf(BILLING, { max_tokens: 300, model: "big-model", tools: ["calculator", "date"] }) : undefined));
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    fireEvent.click(screen.getByRole("tab", { name: "Configuration" }));
    const panel = screen.getByRole("tabpanel", { name: "Configuration" });
    expect(within(panel).getByText("The live version, v1.")).toBeInTheDocument();
    const pairs = Object.fromEntries([...panel.querySelectorAll("dt")].map((dt) => [dt.textContent, dt.nextElementSibling?.textContent]));
    expect(pairs).toMatchObject({ Model: "big-model", Tools: "calculator, date", "Max steps": "4", "Max tokens": "300", "Top P": "default", Temperature: "default" });
  });

  it("says a change is not tested until it is saved, for someone who can change the agent", async () => {
    serve();
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    expect(screen.getByText("A change in the form is not tested until you save it as a version.")).toBeInTheDocument();
  });

  it("lets an administrator try any version of the organization's agent", async () => {
    serve((path) => (path === "/agents/billing" ? detailOf(BILLING, { versions: STAGED }) : undefined));
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    expect(within(screen.getByLabelText("Version to run")).getAllByRole("option").map((option) => option.textContent)).toContain("Staging (v2)");
  });
});

describe("Agent studio: read-only", () => {
  it("lets a member read an agent and try it, and offers nothing to change", async () => {
    serve();
    open({ name: "billing" }, false);
    await screen.findByRole("heading", { name: "billing" });
    expect(screen.queryByRole("button", { name: "Save as new version" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Version history" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Delete" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Promote to live" })).toBeNull();
    expect(screen.getByLabelText("Description")).toHaveAttribute("readonly");
    tab("Instructions");
    expect(screen.getByLabelText("Instructions")).toHaveAttribute("readonly");
    tab("Tools");
    expect(screen.getByRole("group", { name: "Tools it may use" })).toBeDisabled();
    expect(screen.getByText("Administrators can create and change agents.")).toBeInTheDocument();
    expect(screen.queryByText("A change in the form is not tested until you save it as a version.")).toBeNull();
  });

  it("offers a platform agent only to be customized, even to an administrator", async () => {
    serve();
    open({ name: "support" }, true);
    await screen.findByRole("heading", { name: "support" });
    expect(screen.getByText("Platform agent")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save as new version" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Delete" })).toBeNull();
    expect(screen.getByRole("link", { name: "Customize" })).toHaveAttribute("href", "/app/agents/new?from=support");
    expect(screen.getByLabelText("Description")).toHaveAttribute("readonly");
  });
});

describe("Agent studio: a new agent", () => {
  const fill = () => {
    type("Name", "helper");
    type("Description", "Helps with everyday questions");
    tab("Instructions");
    type("Instructions", "  Be helpful. ");
    tab("Overview");
  };

  it("starts empty with nothing to save, and no agent to try yet", async () => {
    serve();
    open({}, true);
    expect(await screen.findByRole("heading", { name: "New agent" })).toBeInTheDocument();
    expect(screen.getByLabelText("Name")).not.toHaveAttribute("readonly");
    expect(saveButton("Create agent")).toBeDisabled();
    expect(screen.queryByRole("complementary", { name: "Test playground" })).toBeNull();
    expect(screen.getByText("You can test it here once it is saved.")).toBeInTheDocument();
    expect(screen.getByRole("complementary", { name: "Preview and checklist" })).toBeInTheDocument();
    expect(screen.getByText("No changes")).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "Breadcrumb" })).toHaveTextContent("New agent");
  });

  it("asks for a workspace (no 'none' option), keeps Create off until one is chosen, then creates in it", async () => {
    serve((path, init) => (path === "/agents" && init?.method === "POST" ? detailOf(agent({ name: "helper", project_id: "p2", project_name: "People" })) : undefined));
    open({}, true);
    const select = await screen.findByLabelText("Workspace");
    await waitFor(() => expect(within(select).getAllByRole("option")).toHaveLength(3));
    expect(within(select).getAllByRole("option").map((option) => option.textContent)).toEqual(["Choose a workspace", "Finance", "People"]);
    fill();
    expect(saveButton("Create agent")).toBeDisabled();
    expect(screen.getByRole("group", { name: "Problems to fix" })).toHaveTextContent("Workspace");
    expect(callTo("/agents")).toBeUndefined();
    fireEvent.change(screen.getByLabelText("Workspace"), { target: { value: "p2" } });
    expect(saveButton("Create agent")).toBeEnabled();
    fireEvent.click(saveButton("Create agent"));
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/app/agents/library/helper"));
    expect(bodyOf(callTo("/agents")!)).toMatchObject({ name: "helper", description: "Helps with everyday questions", instructions: "Be helpful.", handoff_mode: "none", handoffs: [], project_id: "p2" });
    expect(bodyOf(callTo("/agents")!)).not.toHaveProperty("request_id");
  });

  it("refuses a bad or reserved name beside the field", async () => {
    serve();
    open({}, true);
    await screen.findByLabelText("Name");
    type("Name", "Bad Name");
    expect(screen.getByText(/Use 2 to 63 characters: lowercase letters, digits and hyphens/)).toBeInTheDocument();
    type("Name", "auto");
    expect(screen.getByText('"auto" is reserved. Choose another name.')).toBeInTheDocument();
  });

  it("shows the server's reason when a create is refused, and keeps what was written", async () => {
    serve((path, init) => (path === "/agents" && init?.method === "POST" ? new ApiError("An organization can define at most 50 agents.", 409) : undefined));
    open({}, true);
    await inWorkspace();
    fill();
    fireEvent.click(saveButton("Create agent"));
    expect(await screen.findByText("An organization can define at most 50 agents.")).toBeInTheDocument();
    expect(screen.getByLabelText("Name")).toHaveValue("helper");
    expect(replace).not.toHaveBeenCalled();
  });

  it("is for administrators only", async () => {
    serve();
    open({}, false);
    expect(await screen.findByText(/Only administrators can create agents/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Name")).toBeNull();
  });

  it("puts the organization's copy of a platform agent in a workspace, keeping its name and instructions", async () => {
    serve((path, init) => (path === "/agents" && init?.method === "POST" ? detailOf(agent({ name: "support", project_id: "p1", project_name: "Finance" })) : undefined));
    open({ from: "support" }, true);
    expect(await screen.findByRole("heading", { name: "support" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Customize support" })).toBeNull();
    expect(screen.getByText("Customizing a platform agent. Saving creates your organization's own copy in the workspace you choose.")).toBeInTheDocument();
    expect(screen.getByText("Platform agent")).toBeInTheDocument();
    expect(screen.getByLabelText("Name")).toHaveValue("support");
    expect(screen.getByLabelText("Name")).toHaveAttribute("readonly");
    tab("Instructions");
    expect(screen.getByLabelText("Instructions")).toHaveValue("You are support.");
    tab("Overview");
    expect(saveButton("Save")).toBeDisabled();
    await inWorkspace();
    fireEvent.click(saveButton("Save"));
    await waitFor(() => expect(callTo("/agents")).toBeDefined());
    expect(bodyOf(callTo("/agents")!)).toMatchObject({ name: "support", project_id: "p1" });
  });
});

describe("Agent studio: an approved request in the address", () => {
  it("fills the form from the request, locks its workspace, says which request it is for, and sends request_id", async () => {
    at("?request=req_77&name=Ticket%20Triage&purpose=Sorts%20incoming%20support%20tickets&project=p1");
    serve((path, init) => (path === "/agents" && init?.method === "POST" ? detailOf(agent({ name: "ticket-triage", project_id: "p1", project_name: "Finance" })) : undefined));
    open({}, true);
    expect(await screen.findByText("Building this agent for request req_77")).toBeInTheDocument();
    expect(screen.getByLabelText("Name")).toHaveValue("ticket-triage");
    expect(screen.getByLabelText("Description")).toHaveValue("Sorts incoming support tickets");
    await waitFor(() => expect(screen.getByLabelText("Workspace")).toHaveValue("Finance"));
    expect(screen.getByLabelText("Workspace")).toHaveAttribute("readonly");
    tab("Instructions");
    type("Instructions", "Be helpful.");
    fireEvent.click(saveButton("Create agent"));
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/app/agents/library/ticket-triage"));
    expect(bodyOf(callTo("/agents")!)).toMatchObject({ name: "ticket-triage", description: "Sorts incoming support tickets", project_id: "p1", request_id: "req_77" });
    expect(window.location.search).toBe("");
  });

  it("lets the name from the request be edited before it is sent", async () => {
    at("?request=req_77&name=Ticket%20Triage&purpose=Sorts%20incoming%20support%20tickets&project=p1");
    serve((path, init) => (path === "/agents" && init?.method === "POST" ? detailOf(agent({ name: "triage" })) : undefined));
    open({}, true);
    await screen.findByText("Building this agent for request req_77");
    type("Name", "triage");
    tab("Instructions");
    type("Instructions", "Be helpful.");
    fireEvent.click(saveButton("Create agent"));
    await waitFor(() => expect(callTo("/agents")).toBeDefined());
    expect(bodyOf(callTo("/agents")!)).toMatchObject({ name: "triage", request_id: "req_77" });
  });

  it("shows the server's reason when a request does not fit, and keeps the form and the request", async () => {
    at("?request=req_77&name=Ticket%20Triage&purpose=Sorts%20incoming%20support%20tickets&project=p1");
    serve((path, init) => (path === "/agents" && init?.method === "POST" ? new ApiError("That request was already carried out.", 409) : undefined));
    open({}, true);
    await screen.findByText("Building this agent for request req_77");
    tab("Instructions");
    type("Instructions", "Be helpful.");
    fireEvent.click(saveButton("Create agent"));
    expect(await screen.findByText("That request was already carried out.")).toBeInTheDocument();
    expect(screen.getByText("Building this agent for request req_77")).toBeInTheDocument();
  });

  it("opens the agent to delete for a delete request, leaves the confirmation to the person, and passes request_id", async () => {
    at("?request=req_88&delete=billing&project=p1");
    serve((path, init) => (init?.method === "DELETE" ? { name: "billing", versions_deleted: 1, referenced_by: [], platform_agent_now_used: false } : undefined));
    open({ name: "billing" }, true);
    expect(await screen.findByText(/Deleting this agent for request req_88/)).toBeInTheDocument();
    const confirm = screen.getByLabelText(/Type billing/);
    expect(confirm).toHaveValue("");
    expect(screen.getByRole("button", { name: "Delete agent" })).toBeDisabled();
    expect(apiRequest.mock.calls.some(([, init]) => (init as RequestInit | undefined)?.method === "DELETE")).toBe(false);
    fireEvent.change(confirm, { target: { value: "billing" } });
    fireEvent.click(screen.getByRole("button", { name: "Delete agent" }));
    await waitFor(() => expect(apiRequest).toHaveBeenCalledWith("/agents/billing?confirm=billing&request_id=req_88", { method: "DELETE" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/app/agents/library"));
  });

  it("does not tie the deletion of another agent to the request", async () => {
    at("?request=req_88&delete=billing&project=p1");
    serve((path, init) => (init?.method === "DELETE" ? { name: "front", versions_deleted: 1, referenced_by: [], platform_agent_now_used: false } : undefined));
    open({ name: "front" }, true);
    await screen.findByRole("heading", { name: "front" });
    expect(screen.queryByText(/Deleting this agent for request/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    fireEvent.change(screen.getByLabelText(/Type front/), { target: { value: "front" } });
    fireEvent.click(screen.getByRole("button", { name: "Delete agent" }));
    await waitFor(() => expect(apiRequest).toHaveBeenCalledWith("/agents/front?confirm=front", { method: "DELETE" }));
  });

  it("ignores a request in the address for someone who may not change agents", async () => {
    at("?request=req_77&name=Ticket%20Triage&purpose=Sorts%20incoming%20support%20tickets&project=p1");
    serve();
    open({ name: "billing" }, false);
    await screen.findByRole("heading", { name: "billing" });
    expect(screen.queryByText(/for request/)).toBeNull();
  });

  it("ignores an address with no request id", async () => {
    at("?name=Ticket%20Triage");
    serve();
    open({}, true);
    await screen.findByRole("heading", { name: "New agent" });
    expect(screen.queryByText(/for request/)).toBeNull();
    expect(screen.getByLabelText("Name")).toHaveValue("");
  });
});

describe("Agent studio: layout and wording", () => {
  it("titles its sections plainly, with no numbered markers and no tile summary, and one line of how the live version is set up", async () => {
    serve();
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    expect(screen.getByRole("heading", { name: "Identity" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Delete" })).toBeInTheDocument();
    for (const marker of ["01", "02", "03"]) expect(screen.queryByText(marker)).toBeNull();
    expect(screen.queryByRole("heading", { name: /Summary/ })).toBeNull();
    expect(document.querySelector(".agent-config")).toBeNull();
    expect(screen.getByText("Model: chosen per request · 1 tool · answers on its own · up to 4 steps · default generation settings")).toBeInTheDocument();
  });

  it("shows one status chip in the header, and no Built-in or organization chip", async () => {
    serve();
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    const chips = [...document.querySelectorAll(".studio-head .document-state")].map((chip) => chip.textContent);
    expect(chips).toEqual(["Live v1"]);
  });

  it("keeps the playground beside an existing agent, and leaves it out of a new one", async () => {
    serve();
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    expect(screen.getByLabelText("Test playground")).toBeInTheDocument();
    expect(document.querySelector(".studio-layout--single")).toBeNull();
    cleanup();
    open({}, true);
    await screen.findByRole("heading", { name: "New agent" });
    expect(screen.queryByLabelText("Test playground")).toBeNull();
  });

  it("says what the save does in one short line above the bar, and keeps the bar to a status and the buttons", async () => {
    serve();
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    expect(screen.getByText("Saved to staging; promote it to go live.")).toBeInTheDocument();
    const bar = document.querySelector(".studio-bar")!;
    expect(bar).not.toHaveTextContent("Saved to staging");
    expect(bar).toHaveTextContent("No changes");
    tab("Instructions");
    type("Instructions", "You are billing, but brief.");
    expect(bar).toHaveTextContent("Unsaved changes");
    expect(bar.querySelector(".studio-bar__status--dirty")).not.toBeNull();
  });

  it("gives a reason for a disabled save: choose a workspace, or fix the errors", async () => {
    serve();
    open({}, true);
    await screen.findByRole("heading", { name: "New agent" });
    type("Name", "helper");
    type("Description", "Helps with everyday questions");
    tab("Instructions");
    type("Instructions", "Be helpful.");
    expect(saveButton("Create agent")).toBeDisabled();
    expect(saveButton("Create agent")).toHaveAttribute("title", "Choose a workspace");
    expect(saveButton("Create agent")).toHaveAccessibleDescription("Choose a workspace");
    type("Instructions", "");
    expect(saveButton("Create agent")).toHaveAttribute("title", "Fix the errors above");
  });

  it("warns, in the warning colour, that there is no workspace to choose yet", async () => {
    apiRequest.mockImplementation(async (path: string) => (path === "/agents" ? library : path === "/agents/options" ? OPTIONS : path === "/projects" ? [] : undefined));
    open({}, true);
    const help = await screen.findByText("There is no workspace to place the agent in yet. Create one first.");
    expect(help).toHaveClass("field-warning");
  });
});

describe("Agent studio: tiles for tools and hand-offs", () => {
  it("shows the tools and the three hand-off modes as selectable tiles that are still real inputs", async () => {
    serve();
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    tab("Tools");
    expect(document.querySelectorAll(".tile-grid .tile").length).toBeGreaterThanOrEqual(5);
    expect(document.querySelectorAll(".tile-grid--modes .tile")).toHaveLength(6);
    const date = screen.getByRole("checkbox", { name: /date/ });
    expect(date).not.toBeChecked();
    fireEvent.click(date);
    expect(date).toBeChecked();
    expect(screen.getByRole("tab", { name: /Tools/ })).toHaveTextContent("Tools2");
    expect(saveButton()).toBeEnabled();
    fireEvent.click(date);
    expect(screen.getByRole("tab", { name: /Tools/ })).toHaveTextContent("Tools1");
  });

  it("chooses one hand-off mode at a time from the cards", async () => {
    serve();
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    tab("Tools");
    expect(screen.getByRole("radio", { name: /Answers on its own/ })).toBeChecked();
    fireEvent.click(screen.getByRole("radio", { name: /Always hands off/ }));
    expect(screen.getByRole("radio", { name: /Always hands off/ })).toBeChecked();
    expect(screen.getByRole("radio", { name: /Answers on its own/ })).not.toBeChecked();
    expect(screen.getByRole("group", { name: "Hands off to" })).toBeInTheDocument();
  });

  it("cannot change a tile for someone who may only read", async () => {
    serve();
    open({ name: "billing" }, false);
    await screen.findByRole("heading", { name: "billing" });
    tab("Tools");
    expect(screen.getByRole("checkbox", { name: /calculator/ })).toBeDisabled();
    expect(screen.getByRole("radio", { name: /May hand off/ })).toBeDisabled();
  });

  it("groups the model, the limits and the generation settings into cards on the Advanced tab", async () => {
    serve();
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    tab("Advanced");
    expect(screen.getByRole("region", { name: "Model options" })).toContainElement(screen.getByLabelText("Model"));
    expect(screen.getByRole("region", { name: "Limit options" })).toContainElement(screen.getByLabelText("Max steps"));
    expect(screen.getByRole("region", { name: "Limit options" })).toContainElement(screen.getByLabelText("Max tokens"));
    expect(screen.getByRole("group", { name: "Generation settings" })).toContainElement(screen.getByLabelText("Top P"));
    expect(screen.getByRole("group", { name: "Generation settings" })).toContainElement(screen.getByLabelText("Temperature"));
  });
});

describe("Agent studio: the primary button", () => {
  it("is the studio's loud button and says why it is off", async () => {
    serve();
    open({}, true);
    await screen.findByLabelText("Name");
    const create = saveButton("Create agent");
    expect(create).toHaveClass("btn-studio-primary");
    expect(create).toBeDisabled();
    expect(create).toHaveAttribute("title", "Nothing to save yet");
    type("Name", "helper");
    type("Description", "Helps with everyday questions");
    tab("Instructions");
    type("Instructions", "Be helpful.");
    expect(saveButton("Create agent")).toHaveAttribute("title", "Choose a workspace");
    expect(saveButton("Create agent")).toHaveAttribute("aria-describedby");
  });

  it("is the same button when a new version is saved", async () => {
    serve();
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    expect(saveButton()).toHaveClass("btn-studio-primary");
  });
});

describe("Agent studio: preview and checklist for an agent that does not exist yet", () => {
  const checklist = () => screen.getByRole("region", { name: "Before you save" });
  const itemOf = (label: string) => within(checklist()).getByText(label).closest("li") as HTMLElement;

  it("shows how the card will look and follows what is typed", async () => {
    serve();
    open({}, true);
    await screen.findByLabelText("Name");
    const preview = screen.getByRole("region", { name: "Preview" });
    expect(within(preview).getByText("new-agent")).toBeInTheDocument();
    expect(within(preview).getByText("Your description appears here.")).toBeInTheDocument();
    expect(within(preview).getByText("Not saved yet")).toBeInTheDocument();
    expect(within(preview).queryByRole("link")).toBeNull();
    type("Name", "helper");
    type("Description", "Helps with everyday questions");
    expect(within(preview).getByText("helper")).toBeInTheDocument();
    expect(within(preview).getByText("Helps with everyday questions")).toBeInTheDocument();
    tab("Tools");
    fireEvent.click(await screen.findByRole("checkbox", { name: /calculator/ }));
    expect(within(preview).getByText("Calculator")).toBeInTheDocument();
  });

  it("checks items off as the form becomes valid, and says when it is ready", async () => {
    serve();
    open({}, true);
    await screen.findByLabelText("Name");
    expect(itemOf("A name")).toHaveClass("studio-checklist__item--todo");
    expect(itemOf("A workspace to place it in")).toHaveClass("studio-checklist__item--todo");
    expect(itemOf("No tools")).toHaveClass("studio-checklist__item--neutral");
    expect(within(checklist()).getByRole("status")).toHaveTextContent("4 things left");
    type("Name", "helper");
    type("Description", "Helps with everyday questions");
    tab("Instructions");
    type("Instructions", "Be helpful.");
    expect(itemOf("A name")).toHaveClass("studio-checklist__item--done");
    expect(itemOf("A description of what it is for")).toHaveClass("studio-checklist__item--done");
    expect(itemOf("Instructions to follow")).toHaveClass("studio-checklist__item--done");
    expect(within(checklist()).getByRole("status")).toHaveTextContent("1 thing left");
    tab("Overview");
    await inWorkspace();
    expect(itemOf("A workspace to place it in")).toHaveClass("studio-checklist__item--done");
    expect(within(checklist()).getByRole("status")).toHaveTextContent("Ready to save");
    expect(screen.getByText("You can test it here once it is saved.")).toBeInTheDocument();
  });

  it("says what is inherited when customizing a platform agent, and does not ask for a name", async () => {
    serve();
    open({ from: "support" }, true);
    expect(await screen.findByRole("heading", { name: "support" })).toBeInTheDocument();
    expect(screen.getByText("Everything you do not change is inherited from the platform agent.")).toBeInTheDocument();
    expect(within(checklist()).queryByText("A name")).toBeNull();
    expect(within(screen.getByRole("region", { name: "Preview" })).getByText("support")).toBeInTheDocument();
  });

  it("has no preview for an agent that exists: it has the playground instead", async () => {
    serve();
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    expect(screen.queryByRole("region", { name: "Preview" })).toBeNull();
    expect(screen.getByRole("complementary", { name: "Test playground" })).toBeInTheDocument();
  });
});

describe("Agent studio: the Guardrails tab", () => {
  const POLICY = {
    mode: "enforce",
    input_checks: [{ key: "prompt_injection", label: "Prompt injection", description: "Refused before the model is asked." }],
    output_pii: "redact",
    output_redacts: ["E-mail addresses", "API keys"],
    daily_token_budget: 100000,
    tenant_daily_token_quota: 0,
    tenant_requests_per_minute: 120,
    per_agent_overrides: false
  };

  it("shows the organization-wide policy, read-only, with 0 as 'No limit'", async () => {
    serve((path) => (path === "/agents/guardrails" ? POLICY : undefined));
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    tab("Guardrails");
    expect(await screen.findByRole("region", { name: "Status" })).toHaveTextContent("Enforced");
    expect(screen.getByRole("region", { name: "Input checks" })).toHaveTextContent("Prompt injection");
    expect(screen.getByRole("region", { name: "Input checks" })).toHaveTextContent("Refused before the model is asked.");
    expect(screen.getByRole("region", { name: "Output" })).toHaveTextContent("E-mail addresses");
    expect(screen.getByRole("region", { name: "Output" })).toHaveTextContent("API keys");
    const limits = screen.getByRole("region", { name: "Limits" });
    expect(limits).toHaveTextContent("100,000 tokens");
    expect(limits).toHaveTextContent("No limit");
    expect(limits).toHaveTextContent("120 requests");
    expect(screen.getByText("These guardrails apply to every agent and cannot be switched off per agent.")).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: /guardrail/i })).toBeNull();
  });

  it("says monitoring only, and 'Allowed' when personal data is not redacted", async () => {
    serve((path) => (path === "/agents/guardrails" ? { ...POLICY, mode: "monitor", output_pii: "allow" } : undefined));
    open({ name: "billing" }, false);
    await screen.findByRole("heading", { name: "billing" });
    tab("Guardrails");
    expect(await screen.findByRole("region", { name: "Status" })).toHaveTextContent("Monitoring only");
    expect(screen.getByRole("region", { name: "Output" })).toHaveTextContent("Allowed");
  });

  it("shows a loading state while it waits", async () => {
    serve((path) => (path === "/agents/guardrails" ? new Promise(() => undefined) : undefined));
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    tab("Guardrails");
    expect(await screen.findByRole("status", { name: "Loading guardrails" })).toBeInTheDocument();
  });

  it("says what went wrong and tries again", async () => {
    let fail = true;
    serve((path) => (path === "/agents/guardrails" ? (fail ? new ApiError("Guardrails are down.", 500) : POLICY) : undefined));
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    tab("Guardrails");
    expect(await screen.findByRole("alert")).toHaveTextContent("Guardrails are down.");
    fail = false;
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("region", { name: "Status" })).toHaveTextContent("Enforced");
  });

  it("explains an older server that does not report them, and still says they apply", async () => {
    serve((path) => (path === "/agents/guardrails" ? new ApiError("Not Found", 404) : undefined));
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    tab("Guardrails");
    expect(await screen.findByText(/does not report its guardrails/)).toBeInTheDocument();
    expect(screen.getByText("These guardrails apply to every agent and cannot be switched off per agent.")).toBeInTheDocument();
  });

  it("is not read until the tab is opened", async () => {
    serve((path) => (path === "/agents/guardrails" ? POLICY : undefined));
    open({ name: "billing" }, true);
    await screen.findByRole("heading", { name: "billing" });
    expect(apiRequest.mock.calls.some(([path]) => path === "/agents/guardrails")).toBe(false);
  });
});
