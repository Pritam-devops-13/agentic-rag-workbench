import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { UsageTotals } from "@/lib/org-usage";

import { UsageBreakdown, type BreakdownRow, type BreakdownView } from "./usage-breakdown";

const tally = (total: number, calls = 1): UsageTotals => ({ calls, input_tokens: Math.round(total * 0.8), output_tokens: Math.round(total * 0.2), total_tokens: total, estimated_tokens: 0 });
const people = (count: number): BreakdownRow[] => Array.from({ length: count }, (_, index) => ({ key: `r${index}`, label: `Person ${String(index + 1).padStart(2, "0")}`, note: `p${index + 1}@example.com`, usage: tally(1000 - index * 10, 2) }));

const view = (over: Partial<BreakdownView> & Pick<BreakdownView, "key">): BreakdownView => ({ tab: "By x", first: "X", noun: "things", singular: "thing", caption: "Tokens by x", rows: [], whole: 10000, ...over });
const VIEWS = (count = 12): BreakdownView[] => [
  view({ key: "model", tab: "By model", first: "Model", noun: "models", singular: "model", caption: "Tokens by model", rows: [{ key: "luna", label: "luna", usage: tally(2400, 4) }], whole: 3000 }),
  view({ key: "workspace", tab: "By workspace", first: "Workspace", noun: "workspaces", singular: "workspace", caption: "Tokens by workspace", childNoun: "people", whole: 3000, rows: [{ key: "p1", label: "Finance", usage: tally(2000, 3), children: [{ key: "u1", label: "Ada", usage: tally(1500, 2) }, { key: "u2", label: "Grace", usage: tally(500, 1) }] }, { key: "none", label: "No workspace", usage: tally(1000, 1) }] }),
  view({ key: "person", tab: "By person", first: "Person", noun: "people", singular: "person", caption: "Tokens by person", rows: people(count) })
];

afterEach(cleanup);
const tab = (name: string) => screen.getByRole("tab", { name });
const names = () => within(screen.getByRole("table")).getAllByRole("rowheader").map((cell) => cell.querySelector(".ubreak__name")?.textContent);
const open = (name: string, count?: number) => { render(<UsageBreakdown views={VIEWS(count)} />); fireEvent.click(tab(name)); };

describe("UsageBreakdown: the tabs", () => {
  it("is one card with a tab for each view, models first", () => {
    render(<UsageBreakdown views={VIEWS()} />);
    expect(screen.getByRole("heading", { name: "Usage breakdown" })).toBeInTheDocument();
    expect(screen.getAllByRole("tab").map((node) => node.textContent)).toEqual(["By model", "By workspace", "By person"]);
    expect(tab("By model")).toHaveAttribute("aria-selected", "true");
    expect(tab("By workspace")).toHaveAttribute("aria-selected", "false");
    expect(screen.getAllByRole("table")).toHaveLength(1); // only the chosen view is drawn
    expect(screen.getByRole("table", { name: "Tokens by model" })).toBeInTheDocument();
  });

  it("shows another view when its tab is clicked, as a panel the tab labels", () => {
    render(<UsageBreakdown views={VIEWS()} />);
    fireEvent.click(tab("By person"));
    expect(tab("By person")).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("table", { name: "Tokens by person" })).toBeInTheDocument();
    expect(screen.getByRole("tabpanel")).toHaveAttribute("aria-labelledby", tab("By person").id);
    expect(tab("By person")).toHaveAttribute("aria-controls", screen.getByRole("tabpanel").id);
  });

  it("makes only the chosen tab a stop for the Tab key, and moves between tabs with the arrow keys, Home and End", () => {
    render(<UsageBreakdown views={VIEWS()} />);
    expect(tab("By model")).toHaveAttribute("tabindex", "0");
    expect(tab("By person")).toHaveAttribute("tabindex", "-1");
    fireEvent.keyDown(tab("By model"), { key: "ArrowRight" });
    expect(tab("By workspace")).toHaveAttribute("aria-selected", "true");
    expect(tab("By workspace")).toHaveFocus();
    fireEvent.keyDown(tab("By workspace"), { key: "End" });
    expect(tab("By person")).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(tab("By person"), { key: "ArrowRight" });
    expect(tab("By model")).toHaveAttribute("aria-selected", "true"); // round the end
    fireEvent.keyDown(tab("By model"), { key: "ArrowLeft" });
    expect(tab("By person")).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(tab("By person"), { key: "Home" });
    expect(tab("By model")).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(tab("By model"), { key: "a" }); // any other key does nothing
    expect(tab("By model")).toHaveAttribute("aria-selected", "true");
  });

  it("starts each view fresh: what was typed or opened in the last one is not carried over", () => {
    render(<UsageBreakdown views={VIEWS()} />);
    fireEvent.click(tab("By person"));
    fireEvent.change(screen.getByRole("searchbox", { name: "Search people" }), { target: { value: "07" } });
    expect(names()).toEqual(["Person 07"]);
    fireEvent.click(tab("By workspace"));
    fireEvent.click(screen.getByRole("button", { name: "Show people in Finance" }));
    fireEvent.click(tab("By person"));
    expect(screen.getByRole("searchbox", { name: "Search people" })).toHaveValue("");
    expect(names()).toHaveLength(5);
    fireEvent.click(tab("By workspace"));
    expect(screen.getByRole("button", { name: "Show people in Finance" })).toHaveAttribute("aria-expanded", "false"); // closed again
  });

  it("puts a sliding underline under the chosen tab once there is a layout to measure", () => {
    vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockImplementation(function (this: HTMLElement) { return this.getAttribute("role") === "tab" ? 100 : 0; });
    vi.spyOn(HTMLElement.prototype, "offsetLeft", "get").mockImplementation(function (this: HTMLElement) { return this.textContent === "By workspace" ? 100 : this.textContent === "By person" ? 200 : 0; });
    render(<UsageBreakdown views={VIEWS()} />);
    expect(document.querySelector(".utabs__bar")).toHaveStyle({ width: "100px", transform: "translateX(0px)" });
    fireEvent.click(tab("By person"));
    expect(document.querySelector(".utabs__bar")).toHaveStyle({ transform: "translateX(200px)" });
    expect(document.querySelectorAll(".utabs__bar")).toHaveLength(1);
    vi.restoreAllMocks();
  });

  it("draws the chosen tab's own underline when there is nothing to measure, so a choice is always shown", () => {
    render(<UsageBreakdown views={VIEWS()} />);
    expect(document.querySelector(".utabs__bar")).toBeNull();
    expect(document.querySelector(".utabs")).not.toHaveClass("has-bar");
  });
});

describe("UsageBreakdown: money", () => {
  const priced = (cost: number, unpriced = 0): BreakdownRow["usage"] => ({ ...tally(1000, 2), cost_usd: cost, unpriced_calls: unpriced });
  const moneyView = (): BreakdownView[] => [view({ key: "m", tab: "By model", first: "Model", noun: "models", singular: "model", caption: "Usage and cost by model", money: true, whole: 3000, rows: [{ key: "a", label: "luna", usage: priced(3.9) }, { key: "b", label: "haiku", usage: priced(0.00002, 2) }] })];

  it("shows a Cost column, before the share, only when the view asks for money", () => {
    render(<UsageBreakdown views={moneyView()} />);
    expect(within(screen.getByRole("table")).getAllByRole("columnheader").map((cell) => cell.textContent)).toEqual(["Model", "Sent", "Written", "Total", "Calls", "Cost", "Share"]);
    expect(document.querySelector(".ubreak")).toHaveClass("ubreak--cost");
    expect(document.querySelectorAll("col")).toHaveLength(7);
    cleanup();
    render(<UsageBreakdown views={VIEWS()} />);
    expect(within(screen.getByRole("table")).queryByRole("columnheader", { name: "Cost" })).toBeNull();
    expect(document.querySelector(".ubreak")).not.toHaveClass("ubreak--cost");
  });

  it("writes each cost as money, a tiny one as such, and says how many calls had no price", () => {
    render(<UsageBreakdown views={moneyView()} />);
    const rows = within(screen.getByRole("table")).getAllByRole("row").slice(1);
    expect(within(rows[0]).getAllByRole("cell").map((cell) => cell.textContent)).toEqual(["800", "200", "1,000", "2", "$3.90", "33%"]);
    expect(within(rows[1]).getByText("<$0.0001")).toBeInTheDocument();
    expect(within(rows[1]).getByText("2 unpriced")).toBeInTheDocument();
  });
});

describe("UsageBreakdown: the table", () => {
  it("shows the name, what was sent and written, the total, the calls and the share", () => {
    render(<UsageBreakdown views={VIEWS()} />);
    const table = screen.getByRole("table");
    expect(within(table).getAllByRole("columnheader").map((cell) => cell.textContent)).toEqual(["Model", "Sent", "Written", "Total", "Calls", "Share"]);
    expect(within(within(table).getAllByRole("row")[1]).getAllByRole("cell").map((cell) => cell.textContent)).toEqual(["1,920", "480", "2,400", "4", "80%"]);
    expect(screen.getByText("Showing 1 model")).toBeInTheDocument();
  });

  it("starts with the top five and shows the rest on request, then folds back", () => {
    open("By person");
    expect(names()).toHaveLength(5);
    expect(screen.getByText("Showing 5 of 12 people")).toBeInTheDocument();
    const more = screen.getByRole("button", { name: "Show all 12" });
    expect(more).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(more);
    expect(names()).toHaveLength(12);
    expect(screen.getByText("Showing 12 people")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Show the top 5" }));
    expect(names()).toHaveLength(5);
  });

  it("offers no 'show all' when everything is already shown", () => {
    open("By person", 5);
    expect(screen.queryByRole("button", { name: /Show/ })).toBeNull();
  });

  it("searches the view by name or by address, and shows every match whatever the cap", () => {
    open("By person");
    const search = screen.getByRole("searchbox", { name: "Search people" });
    fireEvent.change(search, { target: { value: "person 07" } });
    expect(names()).toEqual(["Person 07"]);
    expect(screen.getByText("Showing 1 of 12 people")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Show all/ })).toBeNull();
    fireEvent.change(search, { target: { value: "p11@" } });
    expect(names()).toEqual(["Person 11"]);
    fireEvent.change(search, { target: { value: "Person 1" } });
    expect(names()).toEqual(["Person 10", "Person 11", "Person 12"]);
  });

  it("has no download of its own: the whole report is exported from the top of the page", () => {
    render(<UsageBreakdown views={VIEWS()} />);
    expect(screen.queryByRole("button", { name: /Download/ })).toBeNull();
  });

  it("offers a search only when there is more than a handful to look through", () => {
    render(<UsageBreakdown views={VIEWS()} />);
    expect(screen.queryByRole("searchbox")).toBeNull(); // one model
    fireEvent.click(tab("By person"));
    expect(screen.getByRole("searchbox", { name: "Search people" })).toBeInTheDocument(); // twelve people
    cleanup();
    open("By person", 5);
    expect(screen.queryByRole("searchbox")).toBeNull(); // five fit on the screen already
    cleanup();
    open("By person", 6);
    expect(screen.getByRole("searchbox", { name: "Search people" })).toBeInTheDocument();
  });

  it("says when a search finds nothing, and comes back when it is cleared", () => {
    open("By person");
    const search = screen.getByRole("searchbox", { name: "Search people" });
    fireEvent.change(search, { target: { value: "nobody" } });
    expect(screen.getByText("No people match “nobody”.")).toBeInTheDocument();
    expect(screen.queryByRole("table")).toBeNull();
    fireEvent.change(search, { target: { value: "" } });
    expect(names()).toHaveLength(5);
  });

  it("opens a row to what it is made of, with their share of that row, and closes it again", () => {
    open("By workspace");
    expect(screen.queryByRole("button", { name: /people in No workspace/ })).toBeNull(); // nothing to open
    const toggle = screen.getByRole("button", { name: "Show people in Finance" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle);
    expect(screen.getByRole("button", { name: "Hide people in Finance" })).toHaveAttribute("aria-expanded", "true");
    const ada = screen.getByText("Ada").closest("tr") as HTMLElement;
    expect(within(ada).getAllByRole("cell").map((cell) => cell.textContent).at(-1)).toBe("75%"); // of Finance's 2,000, not of the whole
    expect(ada).toHaveClass("ubreak__row--nested");
    fireEvent.click(screen.getByRole("button", { name: "Hide people in Finance" }));
    expect(screen.queryByText("Ada")).toBeNull();
  });

  it("draws each share as a bar as wide as the percentage it says", () => {
    render(<UsageBreakdown views={[view({ key: "m", tab: "By model", first: "Model", noun: "models", singular: "model", rows: [{ key: "a", label: "luna", usage: tally(500, 1) }], whole: 1000 })]} />);
    expect(document.querySelector(".ushare__bar > span")).toHaveStyle({ width: "50%" });
    expect(document.querySelector(".ushare__bar")).toHaveAttribute("aria-hidden", "true"); // the percentage is the content
  });

  it("says so when nothing was used by any of them", () => {
    render(<UsageBreakdown views={[view({ key: "m", tab: "By model", noun: "models", singular: "model", rows: [] })]} />);
    expect(screen.getByText("No models used tokens in this period.")).toBeInTheDocument();
  });
});
