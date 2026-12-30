import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AccessFlowDiagram } from "./access-flow-diagram";

afterEach(cleanup);

const node = (container: HTMLElement, id: string) => container.querySelector(`[data-node="${id}"]`) as SVGGElement;
const edge = (container: HTMLElement, id: string) => container.querySelector(`[data-edge="${id}"]`) as SVGGElement;
const person = (name: RegExp | string) => screen.getByRole("button", { name });
const tab = (label: RegExp) => screen.getByRole("button", { name: label });

describe("AccessFlowDiagram", () => {
  it("draws the reference tree for Workspace A in plain words and asks the API for nothing", () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    const { container } = render(<AccessFlowDiagram />);
    expect(screen.getByText(/Access is given to a workspace, and everything inside it follows/)).toBeTruthy();
    expect(screen.getByText("Everything below belongs to one organization")).toBeTruthy();
    ["org", "chats", "ws", "ws-1", "ws-2", "ws-3", "ws-4", "pritam-chats", "sam-chats", "lee-chats", "shared-chat", "alex", "pritam", "sam", "lee", "finance-team"].forEach((id) => expect(node(container, id), id).toBeTruthy());
    expect(["Owner", "Member", "Administrator", "has workspace", "personal chats", "reads, always logged"].every((text) => container.textContent?.includes(text))).toBe(true);
    expect(container.textContent).toContain("Ledger agent");
    expect(fetchSpy).not.toHaveBeenCalled();
    fetchSpy.mockRestore();
  });

  it("has two workspace tabs that redraw the workspace and its contents", () => {
    const { container } = render(<AccessFlowDiagram />);
    expect(tab(/Workspace A \(Finance\)/).getAttribute("aria-pressed")).toBe("true");
    expect(node(container, "ws-4")).toBeTruthy();
    fireEvent.click(tab(/Workspace B \(Legal\)/));
    expect(tab(/Workspace B \(Legal\)/).getAttribute("aria-pressed")).toBe("true");
    expect(container.textContent).toContain("Contract agent");
    expect(container.textContent).toContain("Legal questions");
    expect(container.textContent).not.toContain("Ledger agent");
    expect(node(container, "ws-4")).toBeNull();
    expect(edge(container, "lee-ws")).toBeTruthy();
    expect(edge(container, "team-ws")).toBeNull();
  });

  it("lists each person with their access in both workspaces under the tabs", () => {
    render(<AccessFlowDiagram />);
    const strip = screen.getByRole("group", { name: "Same person, different access" });
    expect(strip.textContent).toContain("Same person, different access");
    ["Pritam: Owner in A · Member in B", "Sam: Member in A · No access in B", "Lee: No access in A · Owner in B", "Alex: Administrator in both"].forEach((label) => expect(screen.getByRole("button", { name: label }), label).toBeTruthy());
    expect(strip.textContent).toContain("Owner in A");
    expect(strip.textContent).toContain("Member in B");
    expect(strip.textContent).toContain("Administrator in both");
  });

  it("shows the legend with every kind, the role pill and the logged reading", () => {
    render(<AccessFlowDiagram />);
    const legend = screen.getByRole("list", { name: "Legend" });
    ["Organization", "Workspace", "Agents", "Folders", "Channels", "Personal chats", "People", "Groups", "A role given", "always logged"].forEach((label) => expect(legend.textContent).toContain(label));
  });

  it("highlights a box and what it touches on hover, and dims the rest", () => {
    const { container } = render(<AccessFlowDiagram />);
    fireEvent.mouseEnter(node(container, "chats"));
    expect(node(container, "chats").getAttribute("data-state")).toBe("active");
    expect(node(container, "org").getAttribute("data-state")).toBe("active");
    expect(node(container, "sam-chats").getAttribute("data-state")).toBe("active");
    expect(node(container, "alex").getAttribute("data-state")).toBe("active");
    expect(node(container, "ws").getAttribute("data-state")).toBe("dim");
    expect(edge(container, "org-chats").getAttribute("data-state")).toBe("active");
    expect(edge(container, "org-ws").getAttribute("data-state")).toBe("dim");
    fireEvent.mouseLeave(node(container, "chats"));
    expect(node(container, "ws").getAttribute("data-state")).toBe("idle");
  });

  it("pins a box on click, explains it in plain words for the tab shown, and unpins on Escape", () => {
    const { container } = render(<AccessFlowDiagram />);
    fireEvent.click(node(container, "pritam"));
    const panel = screen.getByRole("region", { name: "About Pritam" });
    expect(panel.textContent).toMatch(/Pritam is in the Finance team\. Workspace A: Owner\. Can see: Workspace A \(Finance\)/);
    expect(panel.textContent).toMatch(/Owner on Workspace A/);
    expect(node(container, "pritam").getAttribute("aria-pressed")).toBe("true");
    fireEvent.keyDown(container.querySelector(".arch")!, { key: "Escape" });
    expect(screen.queryByRole("region", { name: "About Pritam" })).toBeNull();
  });

  it("follows Pritam: their own chats and the workspace turn active, Sam's chats do not, and the sentence explains it", () => {
    const { container } = render(<AccessFlowDiagram />);
    fireEvent.click(person("Pritam: Owner in A · Member in B"));
    expect(person("Pritam: Owner in A · Member in B").getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByRole("status").textContent).toBe("Pritam is an Owner of Workspace A, so Pritam manages its agents, documents and channels. Pritam's chats stay private. Switch to Workspace B: there Pritam is only a Member.");
    ["ws", "ws-1", "ws-4", "chats", "pritam-chats", "shared-chat"].forEach((id) => expect(node(container, id).getAttribute("data-state"), id).toBe("active"));
    ["sam-chats", "lee-chats", "org", "alex"].forEach((id) => expect(node(container, id).getAttribute("data-state"), id).toBe("dim"));
    expect(edge(container, "pritam-ws").getAttribute("data-group")).toBe("application");
    expect(edge(container, "alex-chats").getAttribute("data-state")).toBe("dim");
  });

  it("keeps the selected person when the tab changes, and updates the highlight and the sentence", () => {
    const { container } = render(<AccessFlowDiagram />);
    fireEvent.click(person("Sam: Member in A · No access in B"));
    expect(node(container, "ws").getAttribute("data-state")).toBe("active");
    expect(screen.getByRole("status").textContent).toMatch(/Member of Workspace A through the Finance team/);
    fireEvent.click(tab(/Workspace B \(Legal\)/));
    expect(person("Sam: Member in A · No access in B").getAttribute("aria-pressed")).toBe("true");
    expect(node(container, "ws").getAttribute("data-state")).toBe("dim");
    expect(node(container, "sam-chats").getAttribute("data-state")).toBe("active");
    expect(screen.getByRole("status").textContent).toMatch(/Sam has no role in Workspace B/);
    fireEvent.click(person("Lee: No access in A · Owner in B"));
    expect(node(container, "ws").getAttribute("data-state")).toBe("active");
    expect(node(container, "ws-1").getAttribute("data-state")).toBe("active");
    expect(screen.getByRole("status").textContent).toMatch(/Lee is an Owner of Workspace B/);
  });

  it("shows Alex reaching everything, with the logged reading of chats drawn as its own line", () => {
    const { container } = render(<AccessFlowDiagram />);
    fireEvent.click(person("Alex: Administrator in both"));
    ["org", "ws", "ws-1", "chats", "pritam-chats", "sam-chats", "lee-chats", "shared-chat"].forEach((id) => expect(node(container, id).getAttribute("data-state"), id).toBe("active"));
    expect(edge(container, "alex-chats").getAttribute("data-kind")).toBe("reads");
    expect(edge(container, "alex-chats").getAttribute("data-state")).toBe("active");
    expect(edge(container, "alex-chats").getAttribute("data-group")).toBe("async");
    expect(edge(container, "alex-chats").textContent).toContain("reads, always logged");
    expect(screen.getByRole("status").textContent).toMatch(/every reading is logged/);
  });

  it("shows everyone again and stops following on Escape", () => {
    const { container } = render(<AccessFlowDiagram />);
    fireEvent.click(person("Lee: No access in A · Owner in B"));
    expect(screen.getByRole("region", { name: "Following Lee" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Show everyone", pressed: false }));
    expect(node(container, "ws").getAttribute("data-state")).toBe("idle");
    expect(screen.queryByRole("status")).toBeNull();
    fireEvent.click(person("Pritam: Owner in A · Member in B"));
    fireEvent.keyDown(container.querySelector(".arch")!, { key: "Escape" });
    expect(screen.queryByRole("region", { name: "Following Pritam" })).toBeNull();
  });
});
