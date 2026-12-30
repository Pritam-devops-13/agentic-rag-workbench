import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import type { Job } from "@/lib/types";

import { useAgentEvaluation } from "./use-agent-evaluation";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const job = (over: Partial<Job> = {}): Job => ({ job_id: "j1", type: "eval.agent", title: "Evaluate billing v3", state: "QUEUED", attempt: 1, max_attempts: 3, progress: {}, result: null, error: null, cancel_requested: false, created_at: "", started_at: null, finished_at: null, version: 1, ...over });

beforeEach(() => { apiRequest.mockReset(); vi.useFakeTimers({ shouldAdvanceTime: true }); });
afterEach(() => { cleanup(); vi.useRealTimers(); });

describe("useAgentEvaluation", () => {
  it("starts a job with the agent, version and questions, and follows it until it ends, then says so once", async () => {
    const onFinished = vi.fn();
    const answers = [job({ state: "RUNNING", version: 2 }), job({ state: "RUNNING", version: 3 }), job({ state: "COMPLETED", version: 4 })];
    apiRequest.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path.startsWith("/jobs?")) return [];
      if (path === "/jobs" && init?.method === "POST") return job();
      if (path === "/jobs/j1") return answers.shift();
      return undefined;
    });
    const hook = renderHook(() => useAgentEvaluation("billing", onFinished));

    let ok = false;
    await act(async () => { ok = await hook.result.current.start(3, ["a", "b"]); });

    expect(ok).toBe(true);
    const post = apiRequest.mock.calls.find(([path]) => path === "/jobs")!;
    expect(JSON.parse((post[1] as RequestInit).body as string)).toEqual({ type: "eval.agent", params: { agent: "billing", version: 3, questions: ["a", "b"] } });
    expect(hook.result.current.job?.state).toBe("QUEUED");

    for (let i = 0; i < 3; i += 1) await act(async () => { await vi.advanceTimersByTimeAsync(2100); });

    expect(hook.result.current.job?.state).toBe("COMPLETED");
    expect(onFinished).toHaveBeenCalledTimes(1);
    expect(apiRequest.mock.calls.filter(([path]) => path === "/jobs/j1")).toHaveLength(3); // stops polling once it has ended
  });

  it("shows why a start was refused", async () => {
    apiRequest.mockImplementation(async (path: string) => {
      if (path.startsWith("/jobs?")) return [];
      throw new ApiError("An evaluation of 'billing' is already running. Wait for it or cancel it.", 409);
    });
    const hook = renderHook(() => useAgentEvaluation("billing", vi.fn()));

    await act(async () => { await hook.result.current.start(3, ["a"]); });

    expect(hook.result.current.error).toMatch(/already running/);
    expect(hook.result.current.job).toBeNull();
  });

  it("picks up an evaluation of this agent that was already running, and ignores another agent's", async () => {
    apiRequest.mockImplementation(async (path: string) => (path.startsWith("/jobs?") ? [job({ job_id: "other", title: "Evaluate support v1" }), job({ state: "RUNNING" })] : job()));
    const hook = renderHook(() => useAgentEvaluation("billing", vi.fn()));

    await waitFor(() => expect(hook.result.current.job?.job_id).toBe("j1"));
  });

  it("shows nothing of one agent's job after another agent is chosen", async () => {
    apiRequest.mockImplementation(async (path: string) => (path.startsWith("/jobs?") ? [job({ state: "RUNNING" })] : job()));
    const hook = renderHook(({ agent }) => useAgentEvaluation(agent, vi.fn()), { initialProps: { agent: "billing" as string | null } });
    await waitFor(() => expect(hook.result.current.job).not.toBeNull());

    hook.rerender({ agent: "support" });

    expect(hook.result.current.job).toBeNull();
  });

  it("loads the recent questions, and reports when it cannot", async () => {
    apiRequest.mockImplementation(async (path: string) => {
      if (path.startsWith("/jobs?")) return [];
      if (path === "/agents/billing/recent-questions") return { questions: ["How do I pay?"] };
      return undefined;
    });
    const hook = renderHook(() => useAgentEvaluation("billing", vi.fn()));
    let found: string[] = [];
    await act(async () => { found = await hook.result.current.recentQuestions(); });
    expect(found).toEqual(["How do I pay?"]);

    apiRequest.mockImplementation(async () => { throw new ApiError("Not allowed", 403); });
    await act(async () => { found = await hook.result.current.recentQuestions(); });
    expect(found).toEqual([]);
    expect(hook.result.current.error).toBe("Not allowed");
  });
});
