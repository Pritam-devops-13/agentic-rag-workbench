import { describe, expect, it } from "vitest";

import { edgePath, layoutAgentGraph, NODE_HEIGHT, NODE_WIDTH, type GraphAgent } from "./agent-graph";

const agent = (name: string, handoffs: string[] = [], handoff_mode: GraphAgent["handoff_mode"] = handoffs.length ? "model" : "none"): GraphAgent => ({ name, handoffs, handoff_mode });
const layers = (agents: GraphAgent[]) => Object.fromEntries(layoutAgentGraph(agents).nodes.map((node) => [node.name, node.layer]));

describe("layoutAgentGraph", () => {
  it("puts the agents nothing hands to first and each hand-off one column further", () => {
    expect(layers([agent("front", ["billing"]), agent("billing", ["refunds"]), agent("refunds")])).toEqual({ front: 0, billing: 1, refunds: 2 });
  });

  it("keeps an agent with no hand-offs in either direction in the first column", () => {
    const graph = layoutAgentGraph([agent("solo"), agent("front", ["billing"]), agent("billing")]);
    expect(Object.fromEntries(graph.nodes.map((node) => [node.name, node.layer]))).toEqual({ billing: 1, front: 0, solo: 0 });
    expect(graph.edges).toHaveLength(1);
  });

  it("lays a column out top to bottom by name and is the same every time", () => {
    const agents = [agent("zeta"), agent("alpha"), agent("mid")];
    const first = layoutAgentGraph(agents);
    expect(first.nodes.map((node) => node.name)).toEqual(["alpha", "mid", "zeta"]);
    expect(first.nodes.map((node) => node.y)).toEqual([...first.nodes.map((node) => node.y)].sort((a, b) => a - b));
    expect(layoutAgentGraph([...agents].reverse())).toEqual(first);
  });

  it("marks what each hand-off is: the agent's choice, or always", () => {
    const graph = layoutAgentGraph([agent("a-one", ["b-two"], "model"), agent("b-two", ["c-three"], "fixed"), agent("c-three")]);
    expect(graph.edges.map((edge) => [edge.from, edge.to, edge.mode])).toEqual([["a-one", "b-two", "model"], ["b-two", "c-three", "fixed"]]);
  });

  it("ignores the hand-offs of an agent that does not hand off", () => {
    expect(layoutAgentGraph([agent("front", ["billing"], "none"), agent("billing")]).edges).toEqual([]);
  });

  it("reports a target that is not in the library instead of drawing it", () => {
    const graph = layoutAgentGraph([agent("front", ["billing", "ghost"]), agent("billing")]);
    expect(graph.missing).toEqual([{ from: "front", to: "ghost" }]);
    expect(graph.edges.map((edge) => edge.to)).toEqual(["billing"]);
  });

  it("ignores a hand-off to itself", () => {
    expect(layoutAgentGraph([agent("loop", ["loop"])]).edges).toEqual([]);
  });

  it("places every agent of a cycle, and marks the edge that goes back", () => {
    const graph = layoutAgentGraph([agent("ping", ["pong"]), agent("pong", ["ping"])]);
    expect(graph.nodes.map((node) => node.name).sort()).toEqual(["ping", "pong"]);
    expect(graph.edges.filter((edge) => edge.back)).toHaveLength(1);
    expect(graph.edges.filter((edge) => !edge.back)).toHaveLength(1);
  });

  it("is empty for an empty library", () => {
    expect(layoutAgentGraph([])).toEqual({ nodes: [], edges: [], missing: [], width: 36, height: 60 });
  });

  it("sizes the drawing to hold every box", () => {
    const graph = layoutAgentGraph([agent("front", ["b-one", "b-two"]), agent("b-one"), agent("b-two")]);
    for (const node of graph.nodes) {
      expect(node.x + NODE_WIDTH).toBeLessThanOrEqual(graph.width);
      expect(node.y + NODE_HEIGHT).toBeLessThanOrEqual(graph.height);
    }
  });
});

describe("edgePath", () => {
  const graph = layoutAgentGraph([agent("front", ["billing"]), agent("billing", ["front"])]);
  const [front, billing] = [graph.nodes.find((n) => n.name === "front")!, graph.nodes.find((n) => n.name === "billing")!];

  it("goes from the right side of one box to the left side of the next", () => {
    expect(edgePath(front, billing, false)).toMatch(new RegExp(`^M ${front.x + NODE_WIDTH} ${front.y + NODE_HEIGHT / 2} C .* ${billing.x} ${billing.y + NODE_HEIGHT / 2}$`));
  });

  it("loops underneath for a hand-off back", () => {
    const path = edgePath(billing, front, true);
    expect(path.startsWith(`M ${billing.x + NODE_WIDTH / 2} ${billing.y + NODE_HEIGHT} C`)).toBe(true);
    expect(path.endsWith(`${front.x + NODE_WIDTH / 2} ${front.y + NODE_HEIGHT}`)).toBe(true);
  });
});
