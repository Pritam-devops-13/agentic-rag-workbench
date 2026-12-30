import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { RegistryAgent } from "@/lib/types";

import { HandoffMap } from "./handoff-map";

const agent = (name: string, handoffs: string[] = [], handoff_mode: RegistryAgent["handoff_mode"] = handoffs.length ? "model" : "none"): RegistryAgent => ({
  name, description: `${name} agent`, version: 1, handoff_mode, handoffs, tools: [], model: null, source: "organization", model_id: null
});

afterEach(cleanup);

describe("HandoffMap", () => {
  it("draws every agent and says in words who can hand off to whom", () => {
    render(<HandoffMap agents={[agent("front", ["billing"]), agent("billing", ["refunds"], "fixed"), agent("refunds")]} selected={null} onSelect={() => undefined} />);
    expect(screen.getAllByRole("button").map((node) => node.getAttribute("aria-label"))).toEqual(["billing. Always hands off.", "front. May hand off.", "refunds. Answers on its own."]);
    const list = screen.getByRole("list", { name: "Hand-offs" });
    expect(within(list).getByText(/may hand off to/).closest("li")).toHaveTextContent("front may hand off to billing");
    expect(within(list).getByText(/always hands off to/).closest("li")).toHaveTextContent("billing always hands off to refunds");
  });

  it("selects an agent by click and by keyboard", () => {
    const onSelect = vi.fn();
    render(<HandoffMap agents={[agent("front", ["billing"]), agent("billing")]} selected="front" onSelect={onSelect} />);
    fireEvent.click(screen.getByRole("button", { name: /^billing/ }));
    fireEvent.keyDown(screen.getByRole("button", { name: /^front/ }), { key: "Enter" });
    fireEvent.keyDown(screen.getByRole("button", { name: /^front/ }), { key: " " });
    fireEvent.keyDown(screen.getByRole("button", { name: /^front/ }), { key: "a" });
    expect(onSelect.mock.calls).toEqual([["billing"], ["front"], ["front"]]);
    expect(screen.getByRole("button", { name: /^front/ })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: /^billing/ })).toHaveAttribute("aria-pressed", "false");
  });

  it("says when a hand-off target is not in the library", () => {
    render(<HandoffMap agents={[agent("front", ["billing", "ghost"]), agent("billing")]} selected={null} onSelect={() => undefined} />);
    expect(screen.getByText(/which is not in the library/).closest("li")).toHaveTextContent("front lists ghost");
  });

  it("explains an empty library and a library where nobody hands off", () => {
    const { rerender } = render(<HandoffMap agents={[]} selected={null} onSelect={() => undefined} />);
    expect(screen.getByText(/nothing to map/)).toBeInTheDocument();
    rerender(<HandoffMap agents={[agent("solo")]} selected={null} onSelect={() => undefined} />);
    expect(screen.getByText(/No agent hands off to another yet/)).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Hand-off map" })).not.toBeInTheDocument();
  });

  it("shortens a very long name in the box", () => {
    const long = "a-very-long-agent-name-indeed-yes";
    render(<HandoffMap agents={[agent("front", [long]), agent(long)]} selected={null} onSelect={() => undefined} />);
    expect(document.querySelector("svg")!.textContent).toContain("a-very-long-agent-nam…");
  });
});
