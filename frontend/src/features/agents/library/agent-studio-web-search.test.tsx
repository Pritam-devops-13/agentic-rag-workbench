import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { WorkspaceUserProvider } from "@/hooks/use-workspace-user";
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

const BILLING: RegistryAgent = { name: "billing", description: "Answers questions about billing", version: 1, handoff_mode: "none", handoffs: [], tools: ["calculator"], model: null, source: "organization", model_id: null, project_id: "p1", project_name: "Finance" };
const detailOf = (over: Partial<RegistryAgentDetail> = {}): RegistryAgentDetail => ({ ...BILLING, instructions: "You are billing.", max_steps: 4, editable: true, warnings: [], versions: [{ version: 1, production: true, staging: false }], ...over });
const BASE: AgentOptions = { tools: [{ name: "calculator", description: "Does arithmetic" }, { name: "date", description: "Today's date" }], models: ["haiku"], limits: { max_steps: 10, instructions_chars: 8000, agents_per_organization: 50 } };
const WITH_SEARCH: AgentOptions = { ...BASE, tools: [...BASE.tools, { name: "web_search", description: "Search the web." }] };

function serve(options: AgentOptions, detail: RegistryAgentDetail = detailOf()) {
  apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
    if (path === "/agents" && !init?.method) return [BILLING];
    if (path === "/agents/options") return options;
    if (path === "/projects") return [{ id: "p1", name: "Finance", description: "", collection_count: 1, can: { edit: true, manage: true } }];
    if (path === "/agents/billing" && !init?.method) return detail;
    return undefined;
  });
}

function open() {
  return render(
    <WorkspaceUserProvider user={{ workos_id: "u1", tenant_id: "org_1", role: "admin", features: { agent_admin: true } }}>
      <AgentStudioPage name="billing" />
    </WorkspaceUserProvider>
  );
}

const toolsTab = async () => {
  await screen.findByRole("heading", { name: "billing" });
  fireEvent.click(screen.getByRole("tab", { name: /Tools/ }));
};

beforeEach(() => { apiRequest.mockReset(); push.mockReset(); replace.mockReset(); });
afterEach(() => { cleanup(); vi.restoreAllMocks(); window.history.replaceState(null, "", "/"); });

describe("Agent web search switch", () => {
  it("is a switch of its own in the Tools tab, off for an agent that does not use it, and not one of the tool cards", async () => {
    serve(WITH_SEARCH);
    open();
    await toolsTab();
    const toggle = screen.getByRole("switch", { name: /Web search/ });
    expect(toggle).not.toBeChecked();
    expect(toggle).toBeEnabled();
    expect(screen.getByText("Web search: Off")).toBeInTheDocument();
    // the cards are the tools that cost nothing to use
    expect(screen.getAllByRole("checkbox").map((box) => box.closest("label")?.textContent)).toEqual([expect.stringContaining("calculator"), expect.stringContaining("date")]);
  });

  it("turns on and off, and the tab counts it as a tool", async () => {
    serve(WITH_SEARCH);
    open();
    await toolsTab();
    const toggle = screen.getByRole("switch", { name: /Web search/ });
    expect(screen.getByRole("tab", { name: /Tools/ })).toHaveTextContent("Tools1");
    fireEvent.click(toggle);
    expect(toggle).toBeChecked();
    expect(screen.getByText("Web search: On")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /Tools/ })).toHaveTextContent("Tools2");
    expect(screen.getByText("Unsaved changes")).toBeInTheDocument();
    fireEvent.click(toggle);
    expect(toggle).not.toBeChecked();
    expect(screen.getByText("No changes")).toBeInTheDocument();
  });

  it("is on for an agent that already has the tool", async () => {
    serve(WITH_SEARCH, detailOf({ tools: ["calculator", "web_search"] }));
    open();
    await toolsTab();
    expect(screen.getByRole("switch", { name: /Web search/ })).toBeChecked();
  });

  it("cannot be turned on while no model is set up for it, and says why", async () => {
    serve(BASE);
    open();
    await toolsTab();
    expect(screen.getByRole("switch", { name: /Web search/ })).toBeDisabled();
    expect(screen.getByText(/No model is set up for web search, or it has been switched off/)).toBeInTheDocument();
  });

  it("can still be turned off when it is on but no model is set up now", async () => {
    serve(BASE, detailOf({ tools: ["calculator", "web_search"] }));
    open();
    await toolsTab();
    const toggle = screen.getByRole("switch", { name: /Web search/ });
    expect(toggle).toBeChecked();
    expect(toggle).toBeEnabled();
    expect(screen.getByText(/cannot search until one is/)).toBeInTheDocument();
    fireEvent.click(toggle);
    expect(toggle).not.toBeChecked();
  });
});
