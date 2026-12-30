"use client";

import { LayoutGrid, List, Network, Plus, RefreshCw } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useState } from "react";

import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { PageHeading } from "@/components/ui/page-heading";
import { SearchField } from "@/components/ui/search-field";
import { AgentsTabs } from "@/features/agents/agents-tabs";
import { useWorkspaces } from "@/hooks/use-channels";
import { useAgentLibrary } from "@/hooks/use-agent-library";
import { useWorkspaceUser } from "@/hooks/use-workspace-user";
import {
  ALL_CHIP,
  agentChips,
  filterByChip,
  filterByStatus,
  matchAgents,
  readPrefs,
  readStars,
  sortAgents,
  writePrefs,
  writeStars,
  type AgentLayout,
  type AgentPrefs,
  type AgentSort,
  type AgentStatus
} from "@/lib/agent-library";
import { parseAgentRequest } from "@/lib/agent-draft";

import { AgentCard } from "./agent-card";
import { HandoffMap } from "./handoff-map";

/** The agents this person can see, as cards (or rows) filtered by where they live (the platform's, or one workspace's), by
 *  status and by a search, in the order they choose. Opening one goes to its own page (agent-studio-page.tsx); who may change
 *  what is the API's decision and the page follows it. This browser remembers the layout, the order, the chip and the stars. */
export default function AgentLibraryPage() {
  const user = useWorkspaceUser();
  const router = useRouter();
  const canManage = user.features?.agent_admin === true;
  const library = useAgentLibrary();
  const { workspaces } = useWorkspaces();
  const [view, setView] = useState<"agents" | "map">("agents");
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState<AgentStatus>("all");
  // What this browser remembered is read when the page first renders (the agents are still loading then, so nothing the server
  // drew can differ) and written back whenever it changes.
  const [prefs, setPrefs] = useState<AgentPrefs>(readPrefs);
  const [starred, setStarred] = useState<string[]>(readStars);
  const { layout, sort, chip } = prefs;
  const setLayout = (value: AgentLayout) => setPrefs((current) => ({ ...current, layout: value }));
  const setSort = (value: AgentSort) => setPrefs((current) => ({ ...current, sort: value }));
  const setChip = (value: string) => setPrefs((current) => ({ ...current, chip: value }));
  useEffect(() => writePrefs(prefs), [prefs]);
  useEffect(() => writeStars(starred), [starred]);
  const toggleStar = useCallback((name: string) => {
    setStarred((current) => (current.includes(name) ? current.filter((item) => item !== name) : [...current, name]));
  }, []);

  // An approved request sends an administrator here with its details in the address: carry them to the page that builds or
  // deletes the agent.
  useEffect(() => {
    if (!canManage) return;
    const context = parseAgentRequest(window.location.search);
    if (!context) return;
    const target = context.deleteAgent ? `/app/agents/library/${encodeURIComponent(context.deleteAgent)}` : "/app/agents/new";
    router.replace(`${target}${window.location.search}`);
  }, [canManage, router]);

  const chips = useMemo(() => agentChips(library.agents, workspaces), [library.agents, workspaces]);
  // A remembered chip whose place has no agents any more (or that is not loaded yet) shows everything.
  const activeChip = chips.some((item) => item.key === chip) ? chip : ALL_CHIP;
  const anyWaiting = useMemo(() => library.agents.some((agent) => agent.staging_version != null), [library.agents]);
  const shown = useMemo(
    () => sortAgents(filterByStatus(filterByChip(matchAgents(library.agents, search), activeChip), anyWaiting ? status : "all"), sort, new Set(starred)),
    [library.agents, search, activeChip, anyWaiting, status, sort, starred]
  );
  const filtered = search.trim() !== "" || activeChip !== ALL_CHIP || (anyWaiting && status !== "all");
  const clearFilters = () => { setSearch(""); setChip(ALL_CHIP); setStatus("all"); };

  return (
    <div className="page-stack">
      <PageHeading
        title="Agents"
        description="Agents you can run, the workspace each belongs to, their versions and how they hand off."
        actions={<Button variant="secondary" onClick={() => void library.refresh()} disabled={library.loading || library.busy !== null} icon={<RefreshCw className={library.loading ? "spin" : ""} size={16} />}>Refresh</Button>}
      />
      <AgentsTabs active="library" />
      {library.notice && <Notice tone={library.notice.tone} onDismiss={library.dismissNotice}>{library.notice.text}</Notice>}
      {library.error && <Notice tone="error">{library.error}</Notice>}

      <div className="agent-library-tools">
        <div className="segmented" role="group" aria-label="View">
          <button aria-pressed={view === "agents"} onClick={() => setView("agents")}>Agents</button>
          <button aria-pressed={view === "map"} onClick={() => setView("map")}><Network size={14} aria-hidden="true" /> Hand-off map</button>
        </div>
        {canManage && <Link className="button button--primary agent-library-tools__new" href="/app/agents/new"><Plus size={16} aria-hidden="true" /><span>New agent</span></Link>}
      </div>

      {view === "agents" && chips.length > 2 && (
        <div className="agent-chips" role="group" aria-label="Where the agent lives">
          {chips.map((item) => (
            <button key={item.key} type="button" className="agent-chip" aria-pressed={item.key === activeChip} onClick={() => setChip(item.key)}>
              {item.label}<span className="agent-chip__count" aria-label={`${item.count} ${item.count === 1 ? "agent" : "agents"}`}>{item.count}</span>
            </button>
          ))}
        </div>
      )}

      {view === "agents" && library.agents.length > 0 && (
        <div className="agent-filters">
          <SearchField label="Search agents" value={search} onChange={setSearch} />
          {anyWaiting && (
            <select className="agent-select" aria-label="Status" value={status} onChange={(event) => setStatus(event.target.value as AgentStatus)}>
              <option value="all">All statuses</option>
              <option value="live">Live</option>
              <option value="waiting">Update waiting</option>
            </select>
          )}
          <select className="agent-select" aria-label="Sort" value={sort} onChange={(event) => setSort(event.target.value as AgentSort)}>
            <option value="name">Name (A-Z)</option>
            <option value="updated">Recently updated</option>
            <option value="starred">Starred first</option>
          </select>
          <div className="segmented agent-filters__layout" role="group" aria-label="Layout">
            <button type="button" aria-pressed={layout === "grid"} aria-label="Grid view" title="Grid view" onClick={() => setLayout("grid")}><LayoutGrid size={16} aria-hidden="true" /></button>
            <button type="button" aria-pressed={layout === "list"} aria-label="List view" title="List view" onClick={() => setLayout("list")}><List size={16} aria-hidden="true" /></button>
          </div>
        </div>
      )}

      {view === "map" ? (
        <section className="workflow-panel" aria-label="Hand-off map">
          <h2>Hand-off map</h2>
          <HandoffMap agents={library.agents} selected={null} onSelect={(name) => router.push(`/app/agents/library/${encodeURIComponent(name)}`)} />
        </section>
      ) : library.loading && !library.agents.length ? (
        <p role="status">Loading agents…</p>
      ) : shown.length ? (
        <ul className={`agent-cards agent-cards--${layout}`} aria-label="Agents">
          {shown.map((agent) => <AgentCard key={agent.name} agent={agent} canManage={canManage} layout={layout} starred={starred.includes(agent.name)} onToggleStar={toggleStar} />)}
        </ul>
      ) : library.agents.length ? (
        <div className="agent-empty" role="status">
          <p className="muted">No agents match.</p>
          {filtered && <Button variant="secondary" onClick={clearFilters}>Clear filters</Button>}
        </div>
      ) : (
        <p className="muted">{library.error ? "" : canManage ? "There are no agents yet. Use New agent to write the first one." : "There are no agents yet."}</p>
      )}
      {!canManage && <p className="muted">Administrators can create and change agents.</p>}
    </div>
  );
}
