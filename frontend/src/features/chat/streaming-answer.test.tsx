import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ElapsedWait, StreamingAnswer } from "./streaming-answer";

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => { vi.useRealTimers(); });

function run(ms: number) {
  act(() => { vi.advanceTimersByTime(ms); });
}

describe("StreamingAnswer", () => {
  it("paints a live answer gradually and keeps the page following it", () => {
    const onGrow = vi.fn();
    render(<StreamingAnswer text={"word ".repeat(80)} live settled={false} onGrow={onGrow} onRevealed={() => {}} />);

    expect(screen.queryByText(/word/)).toBeNull(); // nothing yet: the first frame has not run
    run(48);
    const partial = document.querySelector(".md")?.textContent ?? "";
    expect(partial.length).toBeGreaterThan(0);
    expect(partial.length).toBeLessThan(400);
    run(3000);
    expect(document.querySelector(".md")?.textContent?.trim()).toBe("word ".repeat(80).trim());
    expect(onGrow.mock.calls.length).toBeGreaterThan(2); // once per change, so the list can scroll with it
  });

  it("says it is revealed only once the stream has ended and every character is showing", () => {
    const onRevealed = vi.fn();
    const { rerender } = render(<StreamingAnswer text={"abc ".repeat(40)} live settled={false} onGrow={() => {}} onRevealed={onRevealed} />);
    run(3000);
    expect(onRevealed).not.toHaveBeenCalled(); // all showing, but more could still come

    rerender(<StreamingAnswer text={"abc ".repeat(40)} live settled onGrow={() => {}} onRevealed={onRevealed} />);
    expect(onRevealed).toHaveBeenCalled();
  });

  it("shows an old answer at once and never calls it live", () => {
    const onRevealed = vi.fn();
    render(<StreamingAnswer text="From an earlier visit." live={false} settled onGrow={() => {}} onRevealed={onRevealed} />);

    expect(screen.getByText("From an earlier visit.")).toBeTruthy();
    expect(onRevealed).not.toHaveBeenCalled();
  });
});

describe("ElapsedWait", () => {
  it("says nothing for a short wait, then how long it has been", () => {
    const { container } = render(<ElapsedWait />);

    run(2000);
    expect(container.textContent).toBe("");
    run(3000);
    expect(container.textContent).toBe("Waiting for the model… 5 s");
    run(12_000);
    expect(container.textContent).toBe("Waiting for the model… 17 s");
  });

  it("is hidden from screen readers, which would hear a new number every second", () => {
    const { container } = render(<ElapsedWait />);
    run(6000);

    expect(container.querySelector(".typing-wait")?.getAttribute("aria-hidden")).toBe("true");
  });
});
