import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import type { AgentDraft, AgentOptions, RegistryAgent, RegistryAgentDetail } from "@/lib/types";

import { useAgentLibrary } from "./use-agent-library";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const BILLING: RegistryAgent = { name: "billing", description: "Answers billing questions", version: 1, handoff_mode: "none", handoffs: [], tools: ["calculator"], model: null, source: "organization", model_id: "m-1" };
const OPTIONS: AgentOptions = { tools: [{ name: "calculator", description: "Math" }], models: ["local"], limits: { max_steps: 10, instructions_chars: 8000, agents_per_organization: 50 } };
const DETAIL: RegistryAgentDetail = { ...BILLING, instructions: "You handle billing.", max_steps: 4, editable: true, versions: [{ version: 1, production: true, staging: false }], warnings: [] };
const DRAFT: AgentDraft = { description: "Answers billing questions", instructions: "You handle billing.", model: null, tools: ["calculator"], handoffs: [], handoff_mode: "none", max_steps: 4, max_tokens: null, top_p: null, temperature: null };

function serve(over: (path: string, init?: RequestInit) => unknown = () => undefined) {
  apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
    const custom = over(path, init);
    if (custom instanceof Error) throw custom;
    if (custom !== undefined) return custom;
    if (path === "/agents") return init?.method === "POST" ? DETAIL : [BILLING];
    if (path === "/agents/options") return OPTIONS;
    if (path === "/agents/billing") return DETAIL;
    return undefined;
  });
}

async function ready() {
  const hook = renderHook(() => useAgentLibrary());
  await waitFor(() => expect(hook.result.current.loading).toBe(false));
  return hook;
}

beforeEach(() => { apiRequest.mockReset(); });
afterEach(cleanup);

describe("useAgentLibrary", () => {
  it("loads the agents and the options the form needs", async () => {
    serve();
    const { result } = await ready();
    expect(result.current.agents).toEqual([BILLING]);
    expect(result.current.options).toEqual(OPTIONS);
    expect(result.current.error).toBeNull();
  });

  it("says why the list is empty when it could not be loaded", async () => {
    serve((path) => (path === "/agents" ? new ApiError("The registry is unreachable.", 503) : undefined));
    const { result } = await ready();
    expect(result.current.agents).toEqual([]);
    expect(result.current.error).toBe("The registry is unreachable.");
  });

  it("still lists the agents when only the options failed", async () => {
    serve((path) => (path === "/agents/options" ? new ApiError("nope", 500) : undefined));
    const { result } = await ready();
    expect(result.current.agents).toEqual([BILLING]);
    expect(result.current.options).toBeNull();
    expect(result.current.error).toBeNull();
  });

  it("opens an agent, and closes it again", async () => {
    serve();
    const { result } = await ready();
    await act(() => result.current.open("billing"));
    expect(result.current.detail).toEqual(DETAIL);
    await act(() => result.current.open(null));
    expect(result.current.detail).toBeNull();
  });

  it("reports an agent that could not be opened", async () => {
    serve((path) => (path === "/agents/billing" ? new ApiError("Unknown agent.", 404) : undefined));
    const { result } = await ready();
    await act(() => result.current.open("billing"));
    expect(result.current.detail).toBeNull();
    expect(result.current.detailError).toBe("Unknown agent.");
  });

  it("drops a slow answer for an agent that is no longer the one asked for", async () => {
    let releaseFirst: (value: RegistryAgentDetail) => void = () => undefined;
    serve((path) => {
      if (path === "/agents/billing") return new Promise<RegistryAgentDetail>((resolve) => { releaseFirst = resolve; });
      if (path === "/agents/support") return { ...DETAIL, name: "support" };
      return undefined;
    });
    const { result } = await ready();
    let first: Promise<void> = Promise.resolve();
    act(() => { first = result.current.open("billing"); });
    await act(() => result.current.open("support"));
    await act(async () => { releaseFirst(DETAIL); await first; });
    expect(result.current.detail?.name).toBe("support");
  });

  it("creates an agent from the name and the draft, shows it and refreshes the list", async () => {
    serve();
    const { result } = await ready();
    let done = false;
    await act(async () => { done = await result.current.create("billing", DRAFT, { project_id: "p1" }); });
    expect(done).toBe(true);
    expect(apiRequest).toHaveBeenCalledWith("/agents", { method: "POST", body: JSON.stringify({ name: "billing", ...DRAFT, project_id: "p1" }) });
    expect(result.current.detail).toEqual(DETAIL);
    expect(apiRequest.mock.calls.filter(([path]) => path === "/agents")).toHaveLength(3); // load, the POST, the refresh
    expect(result.current.notice).toEqual({ tone: "success", text: "The agent billing was created and is live." });
  });

  it("sends nothing for a new agent without a workspace, and says to choose one", async () => {
    serve();
    const { result } = await ready();
    const before = apiRequest.mock.calls.length;
    let done = true;
    await act(async () => { done = await result.current.create("billing", DRAFT, { project_id: undefined }); });
    expect(done).toBe(false);
    expect(apiRequest.mock.calls).toHaveLength(before);
    expect(result.current.notice).toEqual({ tone: "error", text: "An agent belongs to a workspace: choose which one." });
  });

  it("explains a refused create and keeps going", async () => {
    serve((path, init) => (path === "/agents" && init?.method === "POST" ? new ApiError("'billing' already exists in this organization; add a version to it.", 409) : undefined));
    const { result } = await ready();
    let done = true;
    await act(async () => { done = await result.current.create("billing", DRAFT, { project_id: "p1" }); });
    expect(done).toBe(false);
    expect(result.current.notice).toEqual({ tone: "error", text: "'billing' already exists in this organization; add a version to it." });
    expect(result.current.busy).toBeNull();
  });

  it("adds a version to staging and says it is not live yet", async () => {
    const withStaging = { ...DETAIL, versions: [{ version: 1, production: true, staging: false }, { version: 2, production: false, staging: true }] };
    serve((path) => (path === "/agents/billing/versions" ? withStaging : undefined));
    const { result } = await ready();
    await act(async () => { await result.current.addVersion("billing", DRAFT); });
    expect(apiRequest).toHaveBeenCalledWith("/agents/billing/versions", { method: "POST", body: JSON.stringify(DRAFT) });
    expect(result.current.detail?.versions).toHaveLength(2);
    expect(result.current.notice?.text).toBe("Version 2 was added to staging. It runs for nobody until you promote it.");
  });

  it("promotes a version", async () => {
    serve((path) => (path === "/agents/billing/promote" ? { ...DETAIL, version: 2 } : undefined));
    const { result } = await ready();
    await act(async () => { await result.current.promote("billing", 2); });
    expect(apiRequest).toHaveBeenCalledWith("/agents/billing/promote", { method: "POST", body: JSON.stringify({ version: 2 }) });
    expect(result.current.detail?.version).toBe(2);
    expect(result.current.notice?.text).toBe("Version 2 of billing is now live.");
  });

  it("sends the reason for a promotion the server's gate would refuse, and says it is recorded", async () => {
    serve((path) => (path === "/agents/billing/promote" ? { ...DETAIL, version: 3 } : undefined));
    const { result } = await ready();
    await act(async () => { await result.current.promote("billing", 3, "Needed for the launch tomorrow."); });
    expect(apiRequest).toHaveBeenCalledWith("/agents/billing/promote", { method: "POST", body: JSON.stringify({ version: 3, override_reason: "Needed for the launch tomorrow." }) });
    expect(result.current.notice?.text).toBe("Version 3 of billing is now live. Your reason is recorded on the version.");
  });

  it("shows a refused promotion and fetches the agent again, because the gate it was shown may be out of date", async () => {
    let gate = false;
    serve((path, init) => {
      if (path === "/agents/billing/promote") return new ApiError("Version 2 cannot be promoted yet: It has not been evaluated.", 409);
      if (path === "/agents/billing" && !init?.method) {
        gate = true;
        return { ...DETAIL, promotion_gate: "require_eval", versions: [{ version: 1, production: true, staging: false }, { version: 2, production: false, staging: true, gate: { passed: false, reasons: ["It has not been evaluated."] } }] };
      }
      return undefined;
    });
    const { result } = await ready();
    let done: boolean | undefined;
    await act(async () => { done = await result.current.promote("billing", 2); });
    expect(done).toBe(false);
    expect(result.current.notice).toEqual({ tone: "error", text: "Version 2 cannot be promoted yet: It has not been evaluated." });
    expect(gate).toBe(true);
    expect(result.current.detail?.versions[1].gate?.passed).toBe(false); // the screen now knows to ask for a reason
  });

  it("does not fetch the agent again after a promotion that worked", async () => {
    serve((path) => (path === "/agents/billing/promote" ? { ...DETAIL, version: 2 } : undefined));
    const { result } = await ready();
    apiRequest.mockClear();
    await act(async () => { await result.current.promote("billing", 2); });
    expect(apiRequest.mock.calls.filter(([path, init]) => path === "/agents/billing" && !(init as RequestInit | undefined)?.method)).toHaveLength(0);
  });

  it("deletes an agent by naming it twice, and reports what it affects", async () => {
    serve((path, init) => (init?.method === "DELETE" ? { name: "billing", versions_deleted: 3, referenced_by: ["front"], platform_agent_now_used: true } : undefined));
    const { result } = await ready();
    await act(() => result.current.open("billing"));
    await act(async () => { await result.current.remove("billing"); });
    expect(apiRequest).toHaveBeenCalledWith("/agents/billing?confirm=billing", { method: "DELETE" });
    expect(result.current.detail).toBeNull();
    expect(result.current.notice?.text).toBe("The agent billing was deleted (3 versions). front still lists it as a hand-off and will skip it. The platform's agent of that name is used again.");
  });

  it("gives a new agent to a workspace and says which request it is built for", async () => {
    serve();
    const { result } = await ready();
    await act(async () => { await result.current.create("billing", DRAFT, { project_id: "p1", request_id: "req_1" }); });
    expect(apiRequest).toHaveBeenCalledWith("/agents", { method: "POST", body: JSON.stringify({ name: "billing", ...DRAFT, project_id: "p1", request_id: "req_1" }) });
  });

  it("sends the workspace but no request when it is not built for one", async () => {
    serve();
    const { result } = await ready();
    await act(async () => { await result.current.create("billing", DRAFT, { project_id: "p1", request_id: null }); });
    const sent = JSON.parse(String((apiRequest.mock.calls.find(([, init]) => (init as RequestInit | undefined)?.method === "POST")![1] as RequestInit).body));
    expect(sent.project_id).toBe("p1");
    expect(sent).not.toHaveProperty("request_id");
  });

  it("passes the request a delete is carried out for", async () => {
    serve((path, init) => (init?.method === "DELETE" ? { name: "billing", versions_deleted: 1, referenced_by: [], platform_agent_now_used: false } : undefined));
    const { result } = await ready();
    await act(async () => { await result.current.remove("billing", "req_9"); });
    expect(apiRequest).toHaveBeenCalledWith("/agents/billing?confirm=billing&request_id=req_9", { method: "DELETE" });
  });

  it("shows the server's reason when a request does not fit the agent", async () => {
    serve((path, init) => (init?.method === "DELETE" ? new ApiError("That request names another agent.", 422) : undefined));
    const { result } = await ready();
    let done = true;
    await act(async () => { done = await result.current.remove("billing", "req_9"); });
    expect(done).toBe(false);
    expect(result.current.notice).toEqual({ tone: "error", text: "That request names another agent." });
  });

  it("says nothing extra when a delete affects nothing else", async () => {
    serve((path, init) => (init?.method === "DELETE" ? { name: "billing", versions_deleted: 1, referenced_by: [], platform_agent_now_used: false } : undefined));
    const { result } = await ready();
    await act(async () => { await result.current.remove("billing"); });
    expect(result.current.notice?.text).toBe("The agent billing was deleted (1 version).");
  });

  it("encodes an agent name into the path", async () => {
    serve();
    const { result } = await ready();
    await act(() => result.current.open("a/b"));
    expect(apiRequest).toHaveBeenCalledWith("/agents/a%2Fb");
  });
});
