import { cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { FluidBackground } from "./fluid-background";

function reducedMotion(matches: boolean) {
  vi.stubGlobal("matchMedia", vi.fn(() => ({ matches, addEventListener: vi.fn(), removeEventListener: vi.fn() })));
}

const getContext = vi.fn();
beforeEach(() => {
  getContext.mockReset();
  getContext.mockReturnValue(null);
  HTMLCanvasElement.prototype.getContext = getContext as unknown as typeof HTMLCanvasElement.prototype.getContext;
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("FluidBackground", () => {
  it("is hidden from assistive technology", () => {
    reducedMotion(false);
    const { container } = render(<FluidBackground />);
    expect(container.firstElementChild).toHaveAttribute("aria-hidden", "true");
  });

  it("does not start drawing for someone who asked for reduced motion", () => {
    reducedMotion(true);
    render(<FluidBackground />);
    expect(getContext).not.toHaveBeenCalled();
  });

  it("draws when motion is allowed and stops listening when it goes away", () => {
    reducedMotion(false);
    const added = vi.spyOn(window, "addEventListener");
    const removed = vi.spyOn(window, "removeEventListener");
    const context = { clearRect: vi.fn(), setTransform: vi.fn(), createRadialGradient: vi.fn(() => ({ addColorStop: vi.fn() })), fillRect: vi.fn(), beginPath: vi.fn(), arc: vi.fn(), fill: vi.fn(), moveTo: vi.fn(), lineTo: vi.fn(), stroke: vi.fn() };
    getContext.mockReturnValue(context);
    const frames = vi.spyOn(window, "requestAnimationFrame").mockImplementation(() => 1);
    const { unmount } = render(<FluidBackground />);
    expect(getContext).toHaveBeenCalledWith("2d");
    expect(frames).toHaveBeenCalled();
    expect(added.mock.calls.map((call) => call[0])).toEqual(expect.arrayContaining(["resize", "pointermove"]));
    unmount();
    expect(removed.mock.calls.map((call) => call[0])).toEqual(expect.arrayContaining(["resize", "pointermove"]));
    frames.mockRestore();
  });

  it("copes with a browser that cannot answer the reduced-motion question", () => {
    vi.stubGlobal("matchMedia", undefined);
    expect(() => render(<FluidBackground />)).not.toThrow();
    expect(getContext).not.toHaveBeenCalled();
  });
});
