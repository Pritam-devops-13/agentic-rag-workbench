import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useSmoothedText } from "./use-smoothed-text";

function frames(count: number) {
  for (let i = 0; i < count; i += 1) act(() => { vi.advanceTimersByTime(16); });
}

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

describe("useSmoothedText", () => {
  it("shows a text that is already whole at once", () => {
    const { result } = renderHook(() => useSmoothedText("An old answer.", false));

    expect(result.current).toEqual({ visible: "An old answer.", caughtUp: true });
  });

  it("starts empty for an answer that streams in, then types it out to the end", () => {
    const text = "x".repeat(300);
    const { result } = renderHook(() => useSmoothedText(text, true));

    expect(result.current.visible).toBe("");
    expect(result.current.caughtUp).toBe(false);
    frames(2);
    const early = result.current.visible.length;
    expect(early).toBeGreaterThan(0);
    expect(early).toBeLessThan(300);
    frames(200);
    expect(result.current).toEqual({ visible: text, caughtUp: true });
  });

  it("carries on from where it was when more text arrives", () => {
    const { result, rerender } = renderHook(({ text }) => useSmoothedText(text, true), { initialProps: { text: "a".repeat(100) } });
    frames(200);
    expect(result.current.caughtUp).toBe(true);

    rerender({ text: "a".repeat(100) + "b".repeat(100) });
    expect(result.current.visible.startsWith("a".repeat(100))).toBe(true);
    expect(result.current.caughtUp).toBe(false);
    frames(200);
    expect(result.current.visible).toBe("a".repeat(100) + "b".repeat(100));
  });

  it("finishes the reveal when the stream ends instead of cutting it short", () => {
    const text = "y".repeat(400);
    const { result, rerender } = renderHook(({ live }) => useSmoothedText(text, live), { initialProps: { live: true } });
    frames(1);

    rerender({ live: false }); // done arrived: the answer is no longer "live"
    expect(result.current.visible.length).toBeLessThan(400);
    frames(200);
    expect(result.current.visible).toBe(text);
  });

  it("shows everything at once for a person who asked for reduced motion", () => {
    vi.stubGlobal("matchMedia", (query: string) => ({ matches: query.includes("reduce"), media: query, addEventListener() {}, removeEventListener() {} }));
    const { result } = renderHook(() => useSmoothedText("All of it.", true));

    expect(result.current).toEqual({ visible: "All of it.", caughtUp: true });
  });

  it("stops asking for frames once everything is showing", () => {
    const ask = vi.spyOn(window, "requestAnimationFrame");
    renderHook(() => useSmoothedText("short", true));
    frames(100);
    const asked = ask.mock.calls.length;
    frames(100);

    expect(ask.mock.calls.length).toBe(asked);
  });
});
