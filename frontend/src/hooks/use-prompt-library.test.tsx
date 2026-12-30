import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import type { PromptDetail, PromptOptions, PromptSummary } from "@/lib/types";

import { usePromptLibrary } from "./use-prompt-library";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const SUMMARY: PromptSummary = { name: "summary", description: "Summaries", version: 1, label: "v1", variables: ["text"], source: "organization" };
const OPTIONS: PromptOptions = { limits: { template_chars: 20000, description_chars: 200, templates_per_organization: 100 } };
const DETAIL: PromptDetail = { ...SUMMARY, template: "Summarize {{ text }}.", editable: true, versions: [{ version: 1, label: "v1", production: true, staging: false, description: "Summaries", template: "Summarize {{ text }}.", variables: ["text"] }] };
const DRAFT = { template: "Summarize {{ text }}.", description: "Summaries" };

function serve(over: (path: string, init?: RequestInit) => unknown = () => undefined) {
  apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
    const custom = over(path, init);
    if (custom instanceof Error) throw custom;
    if (custom !== undefined) return custom;
    if (path === "/prompts") return init?.method === "POST" ? DETAIL : [SUMMARY];
    if (path === "/prompts/options") return OPTIONS;
    if (path === "/prompts/summary") return DETAIL;
    return undefined;
  });
}

async function ready() {
  const hook = renderHook(() => usePromptLibrary());
  await waitFor(() => expect(hook.result.current.loading).toBe(false));
  return hook;
}

beforeEach(() => { apiRequest.mockReset(); });
afterEach(cleanup);

describe("usePromptLibrary", () => {
  it("loads the templates and the limits the form needs", async () => {
    serve();
    const { result } = await ready();
    expect(result.current.prompts).toEqual([SUMMARY]);
    expect(result.current.options).toEqual(OPTIONS);
    expect(result.current.error).toBeNull();
  });

  it("says why the list is empty when it could not be loaded", async () => {
    serve((path) => (path === "/prompts" ? new ApiError("The registry is unreachable.", 503) : undefined));
    const { result } = await ready();
    expect(result.current.prompts).toEqual([]);
    expect(result.current.error).toBe("The registry is unreachable.");
  });

  it("still lists the templates when only the options failed", async () => {
    serve((path) => (path === "/prompts/options" ? new ApiError("nope", 500) : undefined));
    const { result } = await ready();
    expect(result.current.prompts).toEqual([SUMMARY]);
    expect(result.current.options).toBeNull();
    expect(result.current.error).toBeNull();
  });

  it("opens a template, closes it, and reports one that could not be opened", async () => {
    serve();
    const { result } = await ready();
    await act(() => result.current.open("summary"));
    expect(result.current.detail).toEqual(DETAIL);
    await act(() => result.current.open(null));
    expect(result.current.detail).toBeNull();
    serve((path) => (path === "/prompts/summary" ? new ApiError("Unknown template.", 404) : undefined));
    await act(() => result.current.open("summary"));
    expect(result.current.detailError).toBe("Unknown template.");
  });

  it("drops a slow answer for a template that is no longer the one asked for", async () => {
    let releaseFirst: (value: PromptDetail) => void = () => undefined;
    serve((path) => {
      if (path === "/prompts/summary") return new Promise<PromptDetail>((resolve) => { releaseFirst = resolve; });
      if (path === "/prompts/other-one") return { ...DETAIL, name: "other-one" };
      return undefined;
    });
    const { result } = await ready();
    let first: Promise<void> = Promise.resolve();
    act(() => { first = result.current.open("summary"); });
    await act(() => result.current.open("other-one"));
    await act(async () => { releaseFirst(DETAIL); await first; });
    expect(result.current.detail?.name).toBe("other-one");
  });

  it("creates a template from the name and the draft, shows it and refreshes the list", async () => {
    serve();
    const { result } = await ready();
    let done = false;
    await act(async () => { done = await result.current.create("summary", DRAFT); });
    expect(done).toBe(true);
    expect(apiRequest).toHaveBeenCalledWith("/prompts", { method: "POST", body: JSON.stringify({ name: "summary", ...DRAFT }) });
    expect(result.current.detail).toEqual(DETAIL);
    expect(result.current.notice).toEqual({ tone: "success", text: "The template summary was created and is live." });
  });

  it("explains a refused create and keeps going", async () => {
    serve((path, init) => (path === "/prompts" && init?.method === "POST" ? new ApiError("Template syntax error on line 2: unexpected end of template.", 422) : undefined));
    const { result } = await ready();
    let done = true;
    await act(async () => { done = await result.current.create("summary", DRAFT); });
    expect(done).toBe(false);
    expect(result.current.notice).toEqual({ tone: "error", text: "Template syntax error on line 2: unexpected end of template." });
    expect(result.current.busy).toBeNull();
  });

  it("adds a version to staging and says nothing uses it yet", async () => {
    const withStaging = { ...DETAIL, versions: [...DETAIL.versions, { ...DETAIL.versions[0], version: 2, label: "v2", production: false, staging: true }] };
    serve((path) => (path === "/prompts/summary/versions" ? withStaging : undefined));
    const { result } = await ready();
    await act(async () => { await result.current.addVersion("summary", DRAFT); });
    expect(apiRequest).toHaveBeenCalledWith("/prompts/summary/versions", { method: "POST", body: JSON.stringify(DRAFT) });
    expect(result.current.notice?.text).toBe("Version 2 was added to staging. Nothing uses it until you promote it.");
  });

  it("promotes a version", async () => {
    serve((path) => (path === "/prompts/summary/promote" ? { ...DETAIL, version: 2 } : undefined));
    const { result } = await ready();
    await act(async () => { await result.current.promote("summary", 2); });
    expect(apiRequest).toHaveBeenCalledWith("/prompts/summary/promote", { method: "POST", body: JSON.stringify({ version: 2 }) });
    expect(result.current.detail?.version).toBe(2);
    expect(result.current.notice?.text).toBe("Version 2 of summary is now live.");
  });

  it("deletes a template by naming it twice, and says when the platform's comes back", async () => {
    serve((path, init) => (init?.method === "DELETE" ? { name: "summary", versions_deleted: 3, platform_template_now_used: true } : undefined));
    const { result } = await ready();
    await act(() => result.current.open("summary"));
    await act(async () => { await result.current.remove("summary"); });
    expect(apiRequest).toHaveBeenCalledWith("/prompts/summary?confirm=summary", { method: "DELETE" });
    expect(result.current.detail).toBeNull();
    expect(result.current.notice?.text).toBe("The template summary was deleted (3 versions). The platform's template of that name is used again.");
  });

  it("says nothing extra when a delete affects nothing else", async () => {
    serve((path, init) => (init?.method === "DELETE" ? { name: "summary", versions_deleted: 1, platform_template_now_used: false } : undefined));
    const { result } = await ready();
    await act(async () => { await result.current.remove("summary"); });
    expect(result.current.notice?.text).toBe("The template summary was deleted (1 version).");
  });
});
