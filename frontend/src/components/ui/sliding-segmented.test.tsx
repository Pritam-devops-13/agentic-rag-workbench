import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { SlidingSegmented } from "./sliding-segmented";

const OPTIONS = [{ value: "one", label: "One" }, { value: "two", label: "Two" }, { value: "three", label: "Three" }] as const;
const pill = () => document.querySelector<HTMLElement>(".segmented__pill");

afterEach(cleanup);

describe("SlidingSegmented", () => {
  it("is a group of buttons that say which one is pressed, and reports a choice", () => {
    const onChange = vi.fn();
    render(<SlidingSegmented label="Period" options={OPTIONS} value="two" onChange={onChange} />);
    const group = screen.getByRole("group", { name: "Period" });
    expect(group).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Two" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "One" })).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(screen.getByRole("button", { name: "Three" }));
    expect(onChange).toHaveBeenCalledWith("three");
  });

  it("highlights the chosen button itself when there is nothing to measure, so a choice is always shown", () => {
    render(<SlidingSegmented label="Period" options={OPTIONS} value="one" onChange={() => {}} />);
    expect(pill()).toBeNull(); // no layout here: the buttons are 0 wide
    expect(screen.getByRole("group")).not.toHaveClass("has-pill");
    expect(screen.getByRole("button", { name: "One" })).toHaveClass("is-active");
  });

  describe("with a layout to measure", () => {
    const widths: Record<string, number> = { One: 60, Two: 80, Three: 70 };
    const lefts: Record<string, number> = { One: 3, Two: 63, Three: 143 };
    beforeEach(() => {
      vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockImplementation(function (this: HTMLElement) { return widths[this.textContent ?? ""] ?? 0; });
      vi.spyOn(HTMLElement.prototype, "offsetLeft", "get").mockImplementation(function (this: HTMLElement) { return lefts[this.textContent ?? ""] ?? 0; });
    });
    afterEach(() => vi.restoreAllMocks());

    it("puts the highlight under the chosen button, and moves it when the choice changes", () => {
      const { rerender } = render(<SlidingSegmented label="Period" options={OPTIONS} value="one" onChange={() => {}} />);
      expect(pill()).toHaveStyle({ width: "60px", transform: "translateX(3px)" });
      expect(pill()).toHaveAttribute("aria-hidden", "true");
      expect(screen.getByRole("group")).toHaveClass("has-pill");
      rerender(<SlidingSegmented label="Period" options={OPTIONS} value="three" onChange={() => {}} />);
      expect(pill()).toHaveStyle({ width: "70px", transform: "translateX(143px)" });
    });

    it("is one highlight that moves, not one per button", () => {
      render(<SlidingSegmented label="Period" options={OPTIONS} value="two" onChange={() => {}} />);
      expect(document.querySelectorAll(".segmented__pill")).toHaveLength(1);
    });

    it("lets the highlight animate only once it has been placed, so it does not slide in from the corner", async () => {
      render(<SlidingSegmented label="Period" options={OPTIONS} value="one" onChange={() => {}} />);
      expect(screen.getByRole("group")).not.toHaveClass("is-ready");
      await vi.waitFor(() => expect(screen.getByRole("group")).toHaveClass("is-ready"));
    });
  });

  it("can be disabled", () => {
    render(<SlidingSegmented label="Period" options={OPTIONS} value="one" onChange={() => {}} disabled />);
    expect(screen.getByRole("button", { name: "Two" })).toBeDisabled();
  });
});
