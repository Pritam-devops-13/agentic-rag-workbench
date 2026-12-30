"use client";

import { edgePath, layoutAgentGraph, NODE_HEIGHT, NODE_WIDTH } from "@/lib/agent-graph";
import type { RegistryAgent } from "@/lib/types";

type Props = {
  agents: RegistryAgent[];
  selected: string | null;
  onSelect: (name: string) => void;
};

const MODE_LABEL = { none: "Answers on its own", model: "May hand off", fixed: "Always hands off" } as const;

/** Who can hand a question to whom, across the library. A solid line is a hand-off that always happens, a dashed one is
 *  the agent's own choice. The same facts are listed underneath for anyone who cannot use the drawing. */
export function HandoffMap({ agents, selected, onSelect }: Props) {
  const graph = layoutAgentGraph(agents);
  const byName = new Map(graph.nodes.map((node) => [node.name, node]));
  const modeOf = new Map(agents.map((agent) => [agent.name, agent.handoff_mode]));

  if (!agents.length) return <p className="muted">There are no agents yet, so there is nothing to map.</p>;
  if (!graph.edges.length && !graph.missing.length) {
    return <p className="muted">No agent hands off to another yet. When one is set to hand off, the map shows the paths here.</p>;
  }

  return (
    <div className="handoff-map">
      <div className="handoff-map__scroll">
        <svg viewBox={`0 0 ${graph.width} ${graph.height}`} width={graph.width} height={graph.height} role="group" aria-label="Hand-off map">
          <defs>
            <marker id="handoff-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
              <path d="M 0 0 L 10 5 L 0 10 z" className="handoff-map__arrow" />
            </marker>
          </defs>
          {graph.edges.map((edge) => (
            <path key={`${edge.from}>${edge.to}`} d={edgePath(byName.get(edge.from)!, byName.get(edge.to)!, edge.back)} className={`handoff-map__edge handoff-map__edge--${edge.mode}`} markerEnd="url(#handoff-arrow)" fill="none" />
          ))}
          {graph.nodes.map((node) => (
            <g
              key={node.name}
              className={`handoff-map__node ${selected === node.name ? "is-selected" : ""}`}
              transform={`translate(${node.x} ${node.y})`}
              role="button"
              tabIndex={0}
              aria-label={`${node.name}. ${MODE_LABEL[modeOf.get(node.name) ?? "none"]}.`}
              aria-pressed={selected === node.name}
              onClick={() => onSelect(node.name)}
              onKeyDown={(event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); onSelect(node.name); } }}
            >
              <rect width={NODE_WIDTH} height={NODE_HEIGHT} rx={10} />
              <text x={NODE_WIDTH / 2} y={22} textAnchor="middle" className="handoff-map__name">{node.name.length > 22 ? `${node.name.slice(0, 21)}…` : node.name}</text>
              <text x={NODE_WIDTH / 2} y={40} textAnchor="middle" className="handoff-map__mode">{MODE_LABEL[modeOf.get(node.name) ?? "none"]}</text>
            </g>
          ))}
        </svg>
      </div>
      <ul className="handoff-map__legend" aria-label="Hand-offs">
        {graph.edges.map((edge) => <li key={`${edge.from}>${edge.to}`}><strong>{edge.from}</strong> {edge.mode === "fixed" ? "always hands off to" : "may hand off to"} <strong>{edge.to}</strong></li>)}
        {graph.missing.map((gap) => <li key={`${gap.from}>${gap.to}`} className="muted"><strong>{gap.from}</strong> lists <strong>{gap.to}</strong>, which is not in the library; it is skipped until it exists.</li>)}
      </ul>
      <p className="muted"><span className="handoff-map__key handoff-map__key--fixed" aria-hidden="true" /> always &nbsp; <span className="handoff-map__key handoff-map__key--model" aria-hidden="true" /> the agent&apos;s choice</p>
    </div>
  );
}
