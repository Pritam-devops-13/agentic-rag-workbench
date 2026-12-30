"use client";

import { useState, type KeyboardEvent } from "react";

import {
  EDGES, FLOWS, GROUPS, NODES, NODE_H, NODE_W, PILL_H, VIEW_H, VIEW_W,
  connectionsOf, edgesOf, groupById, labelRect, neighboursOf, nodeById, routeOf,
  type DiagramEdge, type DiagramNode, type GroupId
} from "@/lib/architecture-diagram";

type State = "idle" | "active" | "dim";

const CAPTIONS: { text: string; x: number; y: number; group: GroupId }[] = [
  { text: "EDGE", x: 20, y: 72, group: "edge" },
  { text: "APPLICATION AND IDENTITY", x: 360, y: 72, group: "application" },
  { text: "AI PLATFORM", x: 700, y: 72, group: "ai" },
  { text: "MODELS AND GATEWAY", x: 1040, y: 72, group: "ai" },
  { text: "DATA", x: 700, y: 492, group: "data" },
  { text: "ASYNC JOBS", x: 1040, y: 492, group: "async" },
  { text: "OBSERVABILITY", x: 360, y: 992, group: "observability" }
];

function EdgeLine({ edge, state, order }: { edge: DiagramEdge; state: State; order: number | null }) {
  const route = routeOf(edge);
  const source = nodeById(edge.from)?.group ?? "application";
  const showLabel = edge.kind !== "monitor" || state === "active";
  const pill = labelRect(edge);
  return (
    <g className="arch__edge" data-edge={edge.id} data-kind={edge.kind} data-emphasis={edge.emphasis} data-state={state} data-group={source} aria-hidden="true">
      <path d={route.d} fill="none" markerEnd={`url(#${state === "active" ? `arch-arrow-${source}` : "arch-arrow"})`} />
      {showLabel && (
        <g className="arch__label">
          <rect x={pill.x} y={pill.y} width={pill.w} height={PILL_H} rx={PILL_H / 2} />
          <text x={pill.x + pill.w / 2} y={route.label.y} textAnchor="middle">{pill.text}</text>
          {order !== null && (
            <g className="arch__step">
              <circle cx={pill.x + 8} cy={pill.y} r={10} />
              <text x={pill.x + 8} y={pill.y + 4.5} textAnchor="middle">{order}</text>
            </g>
          )}
        </g>
      )}
    </g>
  );
}

function NodeBox({ node, state, pinned, onHover, onPin }: { node: DiagramNode; state: State; pinned: boolean; onHover: (id: string | null) => void; onPin: (id: string) => void }) {
  function onKeyDown(event: KeyboardEvent<SVGGElement>) {
    if (event.key === "Enter" || event.key === " ") { event.preventDefault(); onPin(node.id); }
  }
  return (
    <g
      className="arch__node"
      data-node={node.id}
      data-state={state}
      data-pinned={pinned ? "true" : undefined}
      data-group={node.group}
      role="button"
      tabIndex={0}
      aria-pressed={pinned}
      aria-label={`${node.label}: ${node.sub}`}
      onMouseEnter={() => onHover(node.id)}
      onMouseLeave={() => onHover(null)}
      onFocus={() => onHover(node.id)}
      onBlur={() => onHover(null)}
      onClick={() => onPin(node.id)}
      onKeyDown={onKeyDown}
    >
      <rect className="arch__box" x={node.x} y={node.y} width={NODE_W} height={NODE_H} rx={14} />
      <text className="arch__title" x={node.x + 14} y={node.y + 25}>{node.label}</text>
      <text className="arch__sub" x={node.x + 14} y={node.y + 47}>{node.sub}</text>
    </g>
  );
}

/** A static picture of how the platform's services connect. Hover or focus a box to see what it touches, click it to read
 *  about it, or follow a request step by step. Everything comes from lib/architecture-diagram.ts. */
export function ArchitectureDiagram() {
  const [hovered, setHovered] = useState<string | null>(null);
  const [pinned, setPinned] = useState<string | null>(null);
  const [flowId, setFlowId] = useState<string | null>(null);
  const [step, setStep] = useState(1);
  const [showAll, setShowAll] = useState(false);

  const flow = FLOWS.find((item) => item.id === flowId) ?? null;
  const shown = flow ? flow.steps.slice(0, step) : [];
  const focus = hovered ?? pinned;

  const activeEdges = new Map<string, number | null>();
  const activeNodes = new Set<string>();
  if (flow) {
    shown.forEach((item, index) => {
      activeEdges.set(item.edge, index + 1);
      const edge = EDGES.find((candidate) => candidate.id === item.edge);
      if (edge) { activeNodes.add(edge.from); activeNodes.add(edge.to); }
    });
  } else if (focus) {
    edgesOf(focus).forEach((edge) => activeEdges.set(edge.id, null));
    activeNodes.add(focus);
    neighboursOf(focus).forEach((id) => activeNodes.add(id));
  }
  // The main path is always drawn. The rest appears with the box being looked at, a followed request, or the toggle.
  const drawn = EDGES.filter((edge) => showAll || edge.emphasis === "primary" || activeEdges.has(edge.id))
    .sort((a, b) => Number(activeEdges.has(a.id)) - Number(activeEdges.has(b.id)));
  const highlighting = flow !== null || focus !== null;
  const edgeState = (id: string): State => (!highlighting ? "idle" : activeEdges.has(id) ? "active" : "dim");
  const nodeState = (id: string): State => (!highlighting ? "idle" : activeNodes.has(id) ? "active" : "dim");

  const selected = pinned ? nodeById(pinned) : undefined;
  const connections = pinned ? connectionsOf(pinned) : [];

  function pick(id: string | null) {
    setFlowId(id);
    setStep(1);
    setPinned(null);
  }
  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key !== "Escape") return;
    if (pinned) setPinned(null);
    else if (flowId) pick(null);
  }

  return (
    <div className="arch" onKeyDown={onKeyDown}>
      <div className="arch__controls">
        <div className="arch__flows" role="group" aria-label="Follow a request">
          <span className="arch__flows-label">Follow a request</span>
          <button type="button" aria-pressed={flow === null} onClick={() => pick(null)}>All</button>
          {FLOWS.map((item) => <button type="button" key={item.id} aria-pressed={flowId === item.id} onClick={() => pick(item.id)}>{item.label}</button>)}
        </div>
        <button type="button" className="arch__toggle" aria-pressed={showAll} onClick={() => setShowAll((value) => !value)}>Show all connections</button>
      </div>

      <div className="arch__stage">
        <svg viewBox={`0 0 ${VIEW_W} ${VIEW_H}`} role="group" aria-label="Platform architecture diagram" preserveAspectRatio="xMidYMin meet">
          <defs>
            <marker id="arch-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto-start-reverse"><path d="M 0 0 L 10 5 L 0 10 z" fill="#aab5ae" /></marker>
            {GROUPS.map((group) => <marker key={group.id} id={`arch-arrow-${group.id}`} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto-start-reverse"><path d="M 0 0 L 10 5 L 0 10 z" fill={group.stroke} /></marker>)}
          </defs>
          {CAPTIONS.map((item) => <text key={item.text} className="arch__caption" data-group={item.group} x={item.x} y={item.y}>{item.text}</text>)}
          {drawn.map((edge) => <EdgeLine key={edge.id} edge={edge} state={edgeState(edge.id)} order={activeEdges.get(edge.id) ?? null} />)}
          {NODES.map((node) => <NodeBox key={node.id} node={node} state={nodeState(node.id)} pinned={pinned === node.id} onHover={setHovered} onPin={(id) => { setFlowId(null); setPinned((current) => (current === id ? null : id)); }} />)}
        </svg>
      </div>

      <ul className="arch__legend" aria-label="Legend">
        {GROUPS.map((group) => <li key={group.id}><span data-group={group.id} />{group.label}</li>)}
        <li className="arch__legend-line"><svg width="34" height="10" aria-hidden="true"><line x1="0" y1="5" x2="34" y2="5" stroke="#aab5ae" strokeWidth="2" /></svg>Request</li>
        <li className="arch__legend-line"><svg width="34" height="10" aria-hidden="true"><line x1="0" y1="5" x2="34" y2="5" stroke="#aab5ae" strokeWidth="2" strokeDasharray="5 4" /></svg>Monitoring</li>
      </ul>

      <div className="arch__panels">
        {flow ? (
          <section className="arch__panel" aria-label={`Steps: ${flow.label}`}>
            <h3>{flow.label}</h3>
            <p className="arch__now" role="status">Step {step} of {flow.steps.length}: {flow.steps[step - 1].caption}</p>
            <div className="arch__steps-controls">
              <button type="button" onClick={() => setStep((value) => Math.max(1, value - 1))} disabled={step <= 1}>Previous</button>
              <button type="button" onClick={() => setStep((value) => Math.min(flow.steps.length, value + 1))} disabled={step >= flow.steps.length}>Next</button>
              <button type="button" onClick={() => setStep(flow.steps.length)} disabled={step >= flow.steps.length}>Show all</button>
            </div>
            <ol className="arch__steps">
              {flow.steps.map((item, index) => <li key={`${item.edge}-${index}`} data-current={index === step - 1 ? "true" : undefined} data-done={index < step ? "true" : undefined}>{item.caption}</li>)}
            </ol>
          </section>
        ) : selected ? (
          <section className="arch__panel" aria-label={`About ${selected.label}`}>
            <h3>{selected.label} <span className="arch__chip" style={{ background: groupById(selected.group).fill, borderColor: groupById(selected.group).stroke }}>{groupById(selected.group).label}</span></h3>
            <p>{selected.description}</p>
            <h4>Connections</h4>
            <ul className="arch__connections">
              {connections.map((item, index) => <li key={`${item.other.id}-${index}`}>{item.direction === "to" ? "Sends to" : "Receives from"} <strong>{item.other.label}</strong> <span>{item.label}</span></li>)}
            </ul>
            <button type="button" className="arch__unpin" onClick={() => setPinned(null)}>Unpin</button>
          </section>
        ) : (
          <p className="arch__hint">Hover or focus a component to see what it connects to, click it to read about it, or pick a request above to follow it step by step.</p>
        )}
      </div>
    </div>
  );
}
