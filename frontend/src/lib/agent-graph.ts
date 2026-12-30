import type { HandoffMode } from "@/lib/types";

/** A map of which agents can hand a question to which, laid out in columns: the agents nothing hands to, then the ones
 *  they hand to, and so on. Pure geometry, so it is tested without a browser. */

export type GraphAgent = { name: string; handoffs: string[]; handoff_mode: HandoffMode };
export type GraphNode = { name: string; layer: number; x: number; y: number };
/** "fixed" always passes the answer on; "model" is the agent's own choice. `back` edges point at an earlier column. */
export type GraphEdge = { from: string; to: string; mode: "model" | "fixed"; back: boolean };
export type AgentGraph = {
  nodes: GraphNode[];
  edges: GraphEdge[];
  /** Hand-off targets an agent names that are not in the library: they are skipped until they exist. */
  missing: Array<{ from: string; to: string }>;
  width: number;
  height: number;
};

export const NODE_WIDTH = 176;
export const NODE_HEIGHT = 54;
const GAP_X = 84;
const GAP_Y = 30;
const PAD = 18;

export function layoutAgentGraph(agents: GraphAgent[]): AgentGraph {
  const names = new Set(agents.map((agent) => agent.name));
  const edges: GraphEdge[] = [];
  const missing: AgentGraph["missing"] = [];
  for (const agent of agents) {
    if (agent.handoff_mode === "none") continue;
    for (const target of agent.handoffs) {
      if (target === agent.name) continue;
      if (names.has(target)) edges.push({ from: agent.name, to: target, mode: agent.handoff_mode, back: false });
      else missing.push({ from: agent.name, to: target });
    }
  }

  const sorted = [...names].sort();
  const next = new Map<string, string[]>(sorted.map((name) => [name, []]));
  const hasParent = new Set<string>();
  for (const edge of edges) {
    next.get(edge.from)!.push(edge.to);
    hasParent.add(edge.to);
  }

  // Shortest distance from the agents nothing hands to. A group that only hands to itself has no such agent, so its
  // first name stands in; every agent ends up in some column.
  const layerOf = new Map<string, number>();
  const spread = (start: string) => {
    layerOf.set(start, 0);
    const queue = [start];
    for (let head = 0; head < queue.length; head += 1) {
      const name = queue[head];
      for (const target of [...next.get(name)!].sort()) {
        if (!layerOf.has(target)) {
          layerOf.set(target, layerOf.get(name)! + 1);
          queue.push(target);
        }
      }
    }
  };
  for (const name of sorted) if (!hasParent.has(name) && !layerOf.has(name)) spread(name);
  for (const name of sorted) if (!layerOf.has(name)) spread(name);

  const columns = new Map<number, string[]>();
  for (const name of sorted) {
    const layer = layerOf.get(name)!;
    columns.set(layer, [...(columns.get(layer) ?? []), name]);
  }
  const nodes: GraphNode[] = sorted.map((name) => {
    const layer = layerOf.get(name)!;
    const row = columns.get(layer)!.indexOf(name);
    return { name, layer, x: PAD + layer * (NODE_WIDTH + GAP_X), y: PAD + row * (NODE_HEIGHT + GAP_Y) };
  });

  for (const edge of edges) edge.back = layerOf.get(edge.to)! <= layerOf.get(edge.from)!;
  const layerCount = columns.size ? Math.max(...columns.keys()) + 1 : 0;
  const tallest = columns.size ? Math.max(...[...columns.values()].map((column) => column.length)) : 0;
  return {
    nodes,
    edges,
    missing,
    width: PAD * 2 + layerCount * NODE_WIDTH + Math.max(layerCount - 1, 0) * GAP_X,
    height: PAD * 2 + tallest * NODE_HEIGHT + Math.max(tallest - 1, 0) * GAP_Y + 24
  };
}

/** An SVG path from one agent's box to another's: out of the right side into the left side, or, for a hand-off back to
 *  an earlier column (or within one), a loop underneath. */
export function edgePath(from: GraphNode, to: GraphNode, back: boolean): string {
  if (!back) {
    const x1 = from.x + NODE_WIDTH;
    const y1 = from.y + NODE_HEIGHT / 2;
    const bend = (to.x - x1) / 2;
    return `M ${x1} ${y1} C ${x1 + bend} ${y1}, ${to.x - bend} ${to.y + NODE_HEIGHT / 2}, ${to.x} ${to.y + NODE_HEIGHT / 2}`;
  }
  const x1 = from.x + NODE_WIDTH / 2;
  const y1 = from.y + NODE_HEIGHT;
  const x2 = to.x + NODE_WIDTH / 2;
  const y2 = to.y + NODE_HEIGHT;
  return `M ${x1} ${y1} C ${x1} ${y1 + 46}, ${x2} ${y2 + 46}, ${x2} ${y2}`;
}
