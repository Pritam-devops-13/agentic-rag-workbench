import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import type { Day } from "@/lib/usage-view";

import { TokenChart } from "./usage-chart";

const day = (date: string, total: number): Day => ({ day: date, calls: total > 0 ? 1 : 0, input_tokens: Math.round(total * 0.8), output_tokens: Math.round(total * 0.2), total_tokens: total, estimated_tokens: 0 });
const DAYS = [day("2026-11-01", 0), day("2026-11-02", 1000), day("2026-11-03", 2000)];

afterEach(cleanup);
const axis = () => Array.from(document.querySelectorAll(".uchart__axis span")).map((node) => node.textContent);
const figures = () => Array.from(document.querySelectorAll(".uchart__value")).map((node) => node.textContent);

describe("TokenChart", () => {
  it("has a scale: figures on the axis and the amount on each bar that has one", () => {
    render(<TokenChart days={DAYS} />);
    expect(axis()).toEqual(["0", "500", "1,000", "1,500", "2,000"]);
    expect(figures()).toEqual(["1,000", "2,000"]); // the quiet day has no figure
    expect(document.querySelectorAll(".uchart__grid")).toHaveLength(5);
  });

  it("shows a quiet day as a short bar, not a gap, and the others as stacked sent and written", () => {
    render(<TokenChart days={DAYS} />);
    const bars = Array.from(document.querySelectorAll(".uchart__bar"));
    expect(bars).toHaveLength(3);
    expect(bars[0]).toHaveClass("uchart__bar--none");
    expect(bars[2].querySelectorAll(".uchart__seg--sent, .uchart__seg--written")).toHaveLength(2);
    expect(bars[2]).toHaveStyle({ height: "100%" });
    expect(bars[1]).toHaveStyle({ height: "50%" });
  });

  it("never draws a stacked bar shorter than its figure when the provider gave no split for some of the tokens", () => {
    const unsplit: Day = { day: "2026-11-01", calls: 1, input_tokens: 40, output_tokens: 30, total_tokens: 100, estimated_tokens: 30 };
    render(<TokenChart days={[unsplit]} />);
    const bar = document.querySelector<HTMLElement>(".uchart__bar") as HTMLElement;
    expect(bar).toHaveStyle({ height: "100%" }); // the day's total
    expect(bar).toHaveClass("uchart__bar--all"); // its own colour shows where the parts do not add up
    expect(bar.querySelector(".uchart__seg--written")).toHaveStyle({ height: "30%" });
    expect(bar.querySelector(".uchart__seg--sent")).toHaveStyle({ height: "40%" });
  });

  it("says each day in words for a screen reader, with the split", () => {
    render(<TokenChart days={DAYS} />);
    const list = within(screen.getByRole("list", { name: "Tokens per day" }));
    expect(list.getByText("3 Nov: 2,000 tokens (1,600 sent, 400 written)")).toBeInTheDocument();
    expect(list.getByText("1 Nov: 0 tokens (0 sent, 0 written)")).toBeInTheDocument();
  });

  it("tells the day's figures at once when the pointer is over a day, from a tooltip of its own", () => {
    render(<TokenChart days={DAYS} />);
    const tips = Array.from(document.querySelectorAll(".uchart__tip"));
    expect(tips).toHaveLength(3);
    expect(tips[2].textContent).toBe("3 Nov2,000 tokens1,600 sent · 400 written");
    expect(tips[2]).toHaveAttribute("aria-hidden", "true"); // the words for a screen reader are the hidden text on the day
    expect(document.querySelector(".uchart__bars li")).not.toHaveAttribute("title"); // not the browser's slow one as well
  });

  it("says on how many days anything was used", () => {
    const { rerender } = render(<TokenChart days={DAYS} />);
    expect(screen.getByText("2 active days of 3")).toBeInTheDocument();
    rerender(<TokenChart days={[day("2026-11-05", 12), day("2026-11-04", 0)]} />);
    expect(screen.getByText("1 active day of 2")).toBeInTheDocument();
  });

  it("switches to what was sent, or what was written, on a scale of its own", () => {
    render(<TokenChart days={DAYS} />);
    const group = screen.getByRole("group", { name: "Tokens shown" });
    expect(within(group).getByRole("button", { name: "All" })).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(within(group).getByRole("button", { name: "Written" }));
    expect(within(group).getByRole("button", { name: "Written" })).toHaveAttribute("aria-pressed", "true");
    expect(figures()).toEqual(["200", "400"]);
    expect(axis()).toEqual(["0", "100", "200", "300", "400"]);
    expect(Array.from(document.querySelectorAll(".uchart__bar")).slice(1).every((bar) => bar.classList.contains("uchart__bar--written"))).toBe(true);
    expect(document.querySelectorAll(".uchart__seg")).toHaveLength(0); // one series is one colour, not a stack
    fireEvent.click(within(group).getByRole("button", { name: "Sent" }));
    expect(figures()).toEqual(["800", "1,600"]);
  });

  it("keeps its bars in place when the scale changes, so they can move to their new height", () => {
    render(<TokenChart days={DAYS} />);
    const before = Array.from(document.querySelectorAll(".uchart__bars li"));
    fireEvent.click(screen.getByRole("button", { name: "Sent" }));
    const after = Array.from(document.querySelectorAll(".uchart__bars li"));
    expect(after.every((node, index) => node === before[index])).toBe(true); // the same elements: a transition, not a new chart
  });

  it("explains the colours: both for all, one for a single series", () => {
    render(<TokenChart days={DAYS} />);
    const legend = within(screen.getByRole("list", { name: "What the colours mean" }));
    expect(legend.getByText("Sent to models")).toBeInTheDocument();
    expect(legend.getByText("Written by models")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Sent" }));
    expect(within(screen.getByRole("list", { name: "What the colours mean" })).queryByText("Written by models")).toBeNull();
  });

  it("puts a figure only on the busiest bar when there are many days, and dates that do not collide", () => {
    const month = Array.from({ length: 30 }, (_, index) => day(`2026-11-${String(index + 1).padStart(2, "0")}`, index === 17 ? 900 : 10));
    render(<TokenChart days={month} />);
    expect(figures()).toEqual(["900"]);
    const dates = Array.from(document.querySelectorAll(".uchart__labels span")).map((node) => node.textContent).filter(Boolean);
    expect(dates.length).toBeLessThanOrEqual(9);
    expect(dates[0]).toBe("1 Nov");
  });

  it("copes with a period in which nothing was used", () => {
    render(<TokenChart days={[day("2026-11-01", 0)]} />);
    expect(axis()).toEqual(["0", "1"]);
    expect(screen.getByText("0 active days of 1")).toBeInTheDocument();
  });
});
