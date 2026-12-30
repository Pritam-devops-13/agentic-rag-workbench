"use client";

import { useState, type KeyboardEvent } from "react";

import {
  KINDS, PEOPLE, PILL_H, ROLE_IN, TABS, VIEW_H, VIEW_W,
  accessText, captionOf, connectionsOf, describe, edgesFor, edgesOf, groupOfKind, labelRect, membersOf, neighboursOf, nodeById, nodesFor, pathOf, reachOf,
  type FlowEdge, type FlowNode, type TabId
} from "@/lib/access-flow-diagram";
import { GROUPS } from "@/lib/architecture-diagram";

type State = "idle" | "active" | "dim";

/** Green stands for "can reach" when a person is picked; any other highlight takes the colour of where the line starts. */
const REACH_GROUP = "application";
const CHAT_ARROW = "#0e8a8a";

function Line({ edge, state, tone }: { edge: FlowEdge; state: State; tone: string }) {
  const pill = labelRect(edge);
  return (
    <g className="arch__edge" data-edge={edge.id} data-kind={edge.kind === "reads" ? "reads" : "request"} data-state={state} data-group={tone} aria-hidden="true">
      <path d={pathOf(edge)} fill="none" markerEnd={`url(#${state === "active" ? `flow-arrow-${tone}` : "flow-arrow"})`} />
      {pill && (
        <g className="arch__label">
          <rect x={pill.x} y={pill.y} width={pill.w} height={PILL_H} rx={PILL_H / 2} />
          <text x={pill.cx} y={pill.cy + 6} textAnchor="middle">{pill.text}</text>
        </g>
      )}
    </g>
  );
}

function Box({ node, state, pinned, onHover, onPin }: { node: FlowNode; state: State; pinned: boolean; onHover: (id: string | null) => void; onPin: (id: string) => void }) {
  function onKeyDown(event: KeyboardEvent<SVGGElement>) {
    if (event.key === "Enter" || event.key === " ") { event.preventDefault(); onPin(node.id); }
  }
  const container = node.kind === "group";
  return (
    <g
      className="arch__node"
      data-node={node.id}
      data-state={state}
      data-pinned={pinned ? "true" : undefined}
      data-group={groupOfKind(node.kind)}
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
      <rect className="arch__box" x={node.x} y={node.y} width={node.w} height={node.h} rx={14} />
      <text className="arch__title" x={node.x + 14} y={node.y + (container ? 28 : 25)}>{node.label}</text>
      <text className="arch__sub" x={node.x + 14} y={node.y + (container ? 50 : 47)}>{node.sub}</text>
    </g>
  );
}

/** How an organization, its workspaces and their contents, and people and groups with their roles fit together: dummy data,
 *  nothing is requested. Hover or focus a box to see what it touches, click it to read about it, or follow one person. */
export function AccessFlowDiagram() {
  const [tab, setTab] = useState<TabId>("a");
  const [hovered, setHovered] = useState<string | null>(null);
  const [pinned, setPinned] = useState<string | null>(null);
  const [personId, setPersonId] = useState<string | null>(null);

  const nodes = nodesFor(tab);
  const edges = edgesFor(tab);
  const focus = hovered ?? pinned;
  const focusNode = focus ? nodeById(focus, tab) : undefined;
  const followed = personId ?? (focusNode?.kind === "person" ? focusNode.id : null);

  const activeNodes = new Set<string>();
  const activeEdges = new Set<string>();
  if (followed) {
    const reach = reachOf(followed, tab);
    reach.nodes.forEach((id) => activeNodes.add(id));
    reach.edges.forEach((id) => activeEdges.add(id));
  } else if (focus && focusNode) {
    activeNodes.add(focus);
    neighboursOf(focus, tab).forEach((id) => activeNodes.add(id));
    edgesOf(focus, tab).forEach((edge) => activeEdges.add(edge.id));
    if (focusNode.kind === "group") membersOf(focus).forEach((member) => activeNodes.add(member.id));
  }
  const highlighting = followed !== null || (focus !== null && focusNode !== undefined);
  const nodeState = (id: string): State => (!highlighting ? "idle" : activeNodes.has(id) ? "active" : "dim");
  const edgeState = (id: string): State => (!highlighting ? "idle" : activeEdges.has(id) ? "active" : "dim");
  const tone = (edge: FlowEdge): string => (followed ? (edge.kind === "reads" ? "async" : REACH_GROUP) : groupOfKind(nodeById(edge.from, tab)?.kind ?? "org"));

  const selected = pinned ? nodeById(pinned, tab) : undefined;
  const connections = pinned ? connectionsOf(pinned, tab) : [];
  const person = personId ? nodeById(personId, tab) : undefined;

  function follow(id: string | null) {
    setPersonId(id);
    setPinned(null);
  }
  function switchTab(next: TabId) {
    setTab(next);
    setPinned(null);
    setHovered(null);
  }
  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key !== "Escape") return;
    if (pinned) setPinned(null);
    else if (personId) follow(null);
  }

  return (
    <div className="arch" onKeyDown={onKeyDown}>
      <p className="arch__intro">Access is given to a workspace, and everything inside it follows. People get a role directly or through a group.</p>
      <div className="arch__controls">
        <div className="arch__flows" role="group" aria-label="Workspace">
          <span className="arch__flows-label">Workspace</span>
          {TABS.map((item) => <button type="button" key={item.id} aria-pressed={tab === item.id} onClick={() => switchTab(item.id)}>{item.label} ({item.sub})</button>)}
        </div>
      </div>

      <div className="flow__strip" role="group" aria-label="Same person, different access">
        <span className="arch__flows-label">Same person, different access</span>
        <ul>
          {PEOPLE.map((item) => {
            const roles = ROLE_IN[item.id];
            const both = roles.a === roles.b;
            return (
              <li key={item.id}>
                <button type="button" aria-pressed={personId === item.id} aria-label={accessText(item.id)} onClick={() => follow(personId === item.id ? null : item.id)}>
                  <strong>{item.label}</strong>
                  {both
                    ? <span className="flow__chip" data-here="true">{roles.a} in both</span>
                    : TABS.map((entry) => <span key={entry.id} className="flow__chip" data-here={tab === entry.id} data-none={roles[entry.id] === "No access"}>{roles[entry.id]} in {entry.id.toUpperCase()}</span>)}
                </button>
              </li>
            );
          })}
        </ul>
        <button type="button" className="flow__all" aria-pressed={personId === null} onClick={() => follow(null)}>Show everyone</button>
      </div>

      <div className="arch__stage">
        <svg viewBox={`0 0 ${VIEW_W} ${VIEW_H}`} role="group" aria-label={`How organizations, workspaces and access connect: ${TABS.find((item) => item.id === tab)?.label}`} preserveAspectRatio="xMidYMin meet">
          <defs>
            <marker id="flow-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto-start-reverse"><path d="M 0 0 L 10 5 L 0 10 z" fill="#aab5ae" /></marker>
            {GROUPS.map((group) => <marker key={group.id} id={`flow-arrow-${group.id}`} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto-start-reverse"><path d="M 0 0 L 10 5 L 0 10 z" fill={group.stroke} /></marker>)}
            <marker id="flow-arrow-chat" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto-start-reverse"><path d="M 0 0 L 10 5 L 0 10 z" fill={CHAT_ARROW} /></marker>
          </defs>
          <text className="flow__note" x={695} y={30} textAnchor="middle">Everything below belongs to one organization</text>
          <text className="arch__caption" data-group="identity" x={20} y={196}>PEOPLE AND GROUPS</text>
          <text className="arch__caption" data-group="edge" x={410} y={290}>CONTAINS</text>
          <text className="arch__caption" data-group="chat" x={830} y={290}>CONTAINS</text>
          {edges.map((edge) => <Line key={edge.id} edge={edge} state={edgeState(edge.id)} tone={tone(edge)} />)}
          {nodes.map((node) => <Box key={node.id} node={node} state={nodeState(node.id)} pinned={pinned === node.id} onHover={setHovered} onPin={(id) => { setPersonId(null); setPinned((current) => (current === id ? null : id)); }} />)}
        </svg>
      </div>

      <ul className="arch__legend" aria-label="Legend">
        {KINDS.map((kind) => <li key={kind.id}><span data-group={kind.group} />{kind.label}</li>)}
        <li><span className="flow__pill">Owner</span>A role given to a person or group</li>
        <li><span className="flow__reads" />An administrator reads a chat (always logged)</li>
        <li>A box inside a group belongs to that group</li>
      </ul>

      <div className="arch__panels">
        {person ? (
          <section className="arch__panel" aria-label={`Following ${person.label}`}>
            <h3>{person.label}</h3>
            <p className="arch__now" role="status">{captionOf(person.id, tab)}</p>
            <button type="button" className="arch__unpin" onClick={() => follow(null)}>Show everyone</button>
          </section>
        ) : selected ? (
          <section className="arch__panel" aria-label={`About ${selected.label}`}>
            <h3>{selected.label} <span className="arch__chip" data-group={groupOfKind(selected.kind)}>{KINDS.find((kind) => kind.id === selected.kind)?.label}</span></h3>
            <p>{describe(selected, tab)}</p>
            {connections.length > 0 && (
              <>
                <h4>Connections</h4>
                <ul className="arch__connections">
                  {connections.map((item, index) => <li key={`${item.text}-${index}`}>{item.text}</li>)}
                </ul>
              </>
            )}
            <button type="button" className="arch__unpin" onClick={() => setPinned(null)}>Unpin</button>
          </section>
        ) : (
          <p className="arch__hint">Hover or focus a box to see what it connects to, click it to read about it, or pick a person above.</p>
        )}
      </div>
    </div>
  );
}
