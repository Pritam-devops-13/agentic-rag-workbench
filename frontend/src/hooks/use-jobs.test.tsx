import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import type { Job } from "@/lib/types";

import { useJobs } from "./use-jobs";

const fetchMock = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  authenticatedFetch: (...args: unknown[]) => fetchMock(...args)
}));

const job = (over: Partial<Job> = {}): Job => ({
  job_id: "j1",
  type: "ingest.document",
  title: "handbook.pdf",
  state: "QUEUED",
  attempt: 1,
  max_attempts: 3,
  progress: {},
  result: null,
  error: null,
  cancel_requested: false,
  created_at: "2026-10-28T10:00:00Z",
  started_at: null,
  finished_at: null,
  version: 1,
  ...over
});

const list = (jobs: Job[], etag = 'W/"a"') =>
  new Response(JSON.stringify(jobs), { status: 200, headers: { ETag: etag } });
const one = (value: Job) => new Response(JSON.stringify(value), { status: 200 });

async function settle(ms = 0) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  fetchMock.mockReset();
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("useJobs", () => {
  it("shows jobs that are already running when the page opens", async () => {
    fetchMock.mockImplementation(async () => list([job({ state: "RUNNING", progress: { stage: "chunking" } })]));
    const { result } = renderHook(() => useJobs({ type: "ingest.document" }));
    await settle();
    expect(result.current.jobs).toHaveLength(1);
    expect(result.current.jobs[0].progress.stage).toBe("chunking");
  });

  it("ignores jobs of other types", async () => {
    fetchMock.mockImplementation(async () => list([job({ type: "eval.judge" })]));
    const { result } = renderHook(() => useJobs({ type: "ingest.document" }));
    await settle();
    expect(result.current.jobs).toEqual([]);
  });

  it("sends the ETag back and keeps its state on a 304", async () => {
    fetchMock
      .mockResolvedValueOnce(list([job({ state: "RUNNING" })], 'W/"v1"'))
      .mockRejectedValueOnce(new ApiError("Request failed (304)", 304))
      .mockImplementation(async () => list([job({ state: "RUNNING" })], 'W/"v1"'));
    const { result } = renderHook(() => useJobs({ type: "ingest.document" }));
    await settle();
    await settle(1500);
    const second = fetchMock.mock.calls[1][1] as RequestInit;
    expect((second.headers as Record<string, string>)["If-None-Match"]).toBe('W/"v1"');
    expect(result.current.jobs).toHaveLength(1);
    // a 304 is "nothing changed", not a failure: the next look is on the normal beat, not backed off
    await settle(1500);
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("fetches the final state once a followed job leaves the active list, and reports it once", async () => {
    const onFinished = vi.fn();
    fetchMock
      .mockResolvedValueOnce(list([job({ state: "RUNNING" })], 'W/"v1"'))
      .mockResolvedValueOnce(list([], 'W/"v2"'))
      .mockResolvedValueOnce(one(job({ state: "COMPLETED", version: 5 })))
      .mockImplementation(async () => list([], 'W/"v2"'));
    const { result } = renderHook(() => useJobs({ type: "ingest.document", onFinished }));
    await settle();
    await settle(1500);
    expect(fetchMock.mock.calls[2][0]).toBe("/jobs/j1");
    expect(result.current.jobs[0].state).toBe("COMPLETED");
    await settle(10000);
    expect(onFinished).toHaveBeenCalledTimes(1);
    expect(onFinished.mock.calls[0][0].state).toBe("COMPLETED");
  });

  it("follows a job the caller just created, without waiting for the next tick", async () => {
    fetchMock.mockImplementation(async () => list([], 'W/"v1"'));
    const { result } = renderHook(() => useJobs({ type: "ingest.document" }));
    await settle();
    fetchMock.mockClear();
    fetchMock.mockImplementation(async () => list([job()], 'W/"v2"'));
    act(() => result.current.track(job()));
    expect(result.current.jobs).toHaveLength(1);
    await settle();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const sent = fetchMock.mock.calls[0][1] as RequestInit;
    expect((sent.headers as Record<string, string>)["If-None-Match"]).toBeUndefined();
  });

  it("polls fast while a job runs and slowly when nothing does", async () => {
    fetchMock.mockImplementation(async () => list([job({ state: "RUNNING" })]));
    renderHook(() => useJobs({ type: "ingest.document" }));
    await settle();
    await settle(1500);
    await settle(1500);
    expect(fetchMock).toHaveBeenCalledTimes(3);

    cleanup();
    fetchMock.mockReset();
    fetchMock.mockImplementation(async () => list([]));
    renderHook(() => useJobs({ type: "ingest.document" }));
    await settle();
    await settle(5000);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await settle(5000);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("stops polling when background jobs are switched off", async () => {
    fetchMock.mockRejectedValue(new ApiError("Background jobs are not enabled on this deployment.", 503));
    renderHook(() => useJobs({ type: "ingest.document" }));
    await settle();
    await settle(60000);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("backs off after errors and recovers", async () => {
    fetchMock
      .mockRejectedValueOnce(new Error("network"))
      .mockImplementation(async () => list([job({ state: "RUNNING" })]));
    const { result } = renderHook(() => useJobs({ type: "ingest.document" }));
    await settle();
    expect(result.current.jobs).toEqual([]);
    await settle(3000);
    expect(result.current.jobs).toHaveLength(1);
  });

  it("stops polling after unmount", async () => {
    fetchMock.mockImplementation(async () => list([job({ state: "RUNNING" })]));
    const { unmount } = renderHook(() => useJobs({ type: "ingest.document" }));
    await settle();
    unmount();
    fetchMock.mockClear();
    await settle(30000);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("can dismiss and clear finished jobs, but not running ones", async () => {
    fetchMock.mockImplementation(async () => list([job({ state: "RUNNING" })]));
    const { result } = renderHook(() => useJobs({ type: "ingest.document" }));
    await settle();
    act(() => result.current.track(job({ job_id: "j2", state: "COMPLETED" })));
    expect(result.current.jobs).toHaveLength(2);
    act(() => result.current.clearFinished());
    expect(result.current.jobs.map((item) => item.job_id)).toEqual(["j1"]);
  });
});

it("reports completion again after a failed job is replayed with the same id", async () => {
  const onFinished = vi.fn();
  fetchMock.mockImplementation(async () => list([]));
  const { result } = renderHook(() => useJobs({ type: "ingest.document", onFinished }));
  await settle();
  act(() => result.current.track(job({ state: "FAILED", version: 3 })));
  expect(onFinished).toHaveBeenCalledTimes(1);
  act(() => result.current.track(job({ state: "QUEUED", version: 4 })));
  act(() => result.current.track(job({ state: "COMPLETED", version: 5 })));
  expect(onFinished).toHaveBeenCalledTimes(2);
  expect(onFinished.mock.calls[1][0].state).toBe("COMPLETED");
});
