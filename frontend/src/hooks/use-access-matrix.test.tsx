import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { AccessMatrixSnapshot } from "@/lib/access-matrix";
import { SNAPSHOT } from "@/lib/access-matrix-fixture";
import { ApiError } from "@/lib/api";

import { useAccessMatrix } from "./use-access-matrix";

const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

async function ready() {
  const hook = renderHook(() => useAccessMatrix());
  await waitFor(() => expect(hook.result.current.loading).toBe(false));
  return hook;
}
const later = (over: Partial<AccessMatrixSnapshot>): AccessMatrixSnapshot => ({ ...SNAPSHOT, ...over });

beforeEach(() => {
  apiRequest.mockReset();
});
afterEach(cleanup);

describe("useAccessMatrix", () => {
  it("reads the snapshot once when it opens", async () => {
    apiRequest.mockResolvedValue(SNAPSHOT);
    const { result } = await ready();
    expect(result.current.snapshot).toEqual(SNAPSHOT);
    expect(result.current.error).toBeNull();
    expect(apiRequest).toHaveBeenCalledTimes(1);
    expect(apiRequest).toHaveBeenCalledWith("/org/access/matrix");
  });

  it("says why when it cannot be read, and has no snapshot", async () => {
    apiRequest.mockRejectedValue(new ApiError("The access overview needs WorkOS authentication.", 503));
    const { result } = await ready();
    expect(result.current.snapshot).toBeNull();
    expect(result.current.error).toBe("The access overview needs WorkOS authentication.");
  });

  it("keeps the snapshot while the Refresh button reads again, and shows the spinner only then", async () => {
    let release: (value: AccessMatrixSnapshot) => void = () => undefined;
    apiRequest.mockImplementation(() => (apiRequest.mock.calls.length === 1 ? Promise.resolve(SNAPSHOT) : new Promise<AccessMatrixSnapshot>((resolve) => { release = resolve; })));
    const { result } = await ready();
    let pending: Promise<void> = Promise.resolve();
    act(() => { pending = result.current.refresh(); });
    expect(result.current.reloading).toBe(true);
    expect(result.current.loading).toBe(false);
    expect(result.current.snapshot).toEqual(SNAPSHOT);
    await act(async () => { release(later({ truncated: true })); await pending; });
    expect(result.current.reloading).toBe(false);
    expect(result.current.snapshot?.truncated).toBe(true);
  });

  it("reads again quietly, without the spinner, and keeps the old table if that fails", async () => {
    apiRequest.mockImplementation(async () => {
      if (apiRequest.mock.calls.length > 1) throw new ApiError("Temporarily unavailable.", 503);
      return SNAPSHOT;
    });
    const { result } = await ready();
    let pending: Promise<void> = Promise.resolve();
    act(() => { pending = result.current.refresh(true); });
    expect(result.current.reloading).toBe(false);
    await act(async () => { await pending; });
    expect(result.current.snapshot).toEqual(SNAPSHOT);
    expect(result.current.error).toBe("Temporarily unavailable.");
  });

  it("applies only the newest read when an older one answers late", async () => {
    const answers: Array<(value: AccessMatrixSnapshot) => void> = [];
    apiRequest.mockImplementation(() => new Promise<AccessMatrixSnapshot>((resolve) => { answers.push(resolve); }));
    const { result } = renderHook(() => useAccessMatrix());
    await waitFor(() => expect(answers).toHaveLength(1));
    let second: Promise<void> = Promise.resolve();
    act(() => { second = result.current.refresh(); });
    await act(async () => { answers[1](later({ truncated: true })); await second; });
    await act(async () => { answers[0](SNAPSHOT); });
    expect(result.current.snapshot?.truncated).toBe(true);
  });
});
