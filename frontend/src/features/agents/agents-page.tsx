"use client";

import { Check, LoaderCircle, Plus, RefreshCw, RotateCcw, Trash2, X } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { PageHeading } from "@/components/ui/page-heading";
import { AgentsTabs } from "@/features/agents/agents-tabs";
import { AgentPanel, HitlPanel } from "@/features/agents/run-panels";
import { apiRequest } from "@/lib/api";
import { formatDateTime, formatRelative } from "@/lib/format";
import { runStatus } from "@/lib/run-status";
import { useHistoryPage } from "@/hooks/use-history-page";
import type { HitlHistoryResponse, HitlResumeResponse } from "@/lib/types";

type Thread = {
  thread_id: string;
  request: string;
  proposed_action: string | null;
  status: string;
  risk_level: string | null;
  risk_explanation?: string | null;
  result: string | null;
  updated_at: string;
  days_left: number;
  workflow_kind?: string;
  agent_name?: string | null;
  tool_name?: string | null;
  tool_input?: string | null;
  conversation_id?: string | null;
};
type Detail = { thread: Thread; events: Array<{ id: number; event: string; created_at: string; actor_email: string | null; detail: Record<string, unknown> }> };

export default function AgentsPage() {
  const [approvalOnly, setApprovalOnly] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const [newKind, setNewKind] = useState<"agent" | "approval">("agent");
  const { items: threads, loading, error, hasMore, refresh: load, loadMore } = useHistoryPage<Thread>(`/agents/hitl/threads/page?${approvalOnly ? "status=awaiting_approval" : ""}`);
  const pending = threads.filter((thread) => thread.status === "awaiting_approval");
  const shown = approvalOnly ? pending : threads;
  return <div className="page-stack">
    <PageHeading title="Agents" description="Run a task, review approvals, and inspect checkpoint history." />
    <AgentsTabs active="runs" />
    <div className="agent-workspace">
      <aside className="conversation-rail" aria-label="Agent runs">
        <div className="section-heading"><h2>Runs</h2><Button variant="ghost" onClick={() => setSelected(null)} icon={<Plus size={16} />}>New run</Button></div>
        <div className="run-tabs" role="group" aria-label="Filter runs">
          <button aria-pressed={!approvalOnly} onClick={() => setApprovalOnly(false)}>All runs</button>
          <button aria-pressed={approvalOnly} onClick={() => setApprovalOnly(true)}>Needs approval{pending.length > 0 && <span className="run-tabs__count" aria-label={`${pending.length} waiting`}>{pending.length}</span>}</button>
        </div>
        <p className="muted run-note">Approval threads from agent runs and standalone proposals. Standard answers are in Chat, under Saved.</p>
        {error && <Notice tone="error">{error}</Notice>}
        {loading && !threads.length ? <p role="status">Loading runs…</p> : shown.length ? <ul className="saved-list">{shown.map((thread) => {
          const status = runStatus(thread.status);
          return <li key={thread.thread_id}><button className={`saved-row run-row ${selected === thread.thread_id ? "is-active" : ""}`} onClick={() => setSelected(thread.thread_id)}>
            <strong>{thread.request}</strong>
            <span className="run-row__meta"><span className={`run-chip run-chip--${status.tone}`}>{status.label}</span>{thread.workflow_kind && thread.workflow_kind !== "standalone" && <span className="run-chip run-chip--neutral">{thread.agent_name || thread.workflow_kind}</span>}<time dateTime={thread.updated_at} title={formatDateTime(thread.updated_at)}>{formatRelative(thread.updated_at)}</time></span>
          </button></li>;
        })}</ul> : error ? null : approvalOnly
          ? <p className="muted run-empty">Nothing is waiting for approval.</p>
          : <div className="run-empty"><p className="muted">No approval runs yet. Start one and it appears here.</p><Button variant="secondary" onClick={() => setSelected(null)} icon={<Plus size={16} />}>New run</Button></div>}
        {hasMore && <Button variant="secondary" disabled={loading} onClick={() => void loadMore()}>{loading ? "Loading…" : "Load more runs"}</Button>}
        <Button variant="ghost" disabled={loading} onClick={() => void load()} icon={<RefreshCw size={15} />}>Refresh runs</Button>
      </aside>
      <div className="agent-content">
        {selected ? <ThreadDetail key={selected} id={selected} onChanged={() => void load()} onDeleted={() => { setSelected(null); void load(); }} /> : <>
          <div className="segmented" role="group" aria-label="Run type"><button aria-pressed={newKind === "agent"} onClick={() => setNewKind("agent")}>LangGraph agent</button><button aria-pressed={newKind === "approval"} onClick={() => setNewKind("approval")}>Human approval</button></div>
          {newKind === "agent" ? <AgentPanel onApprovalChanged={() => void load()} /> : <HitlPanel />}
        </>}
      </div>
    </div>
  </div>;
}

function ThreadDetail({ id, onChanged, onDeleted }: { id: string; onChanged: () => void; onDeleted: () => void }) {
  const [detail, setDetail] = useState<Detail | null>(null);
  const [history, setHistory] = useState<HitlHistoryResponse | null>(null);
  const [selectedCheckpoint, setSelectedCheckpoint] = useState<string | null>(null);
  const [edit, setEdit] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState<{ tone: "success" | "error"; text: string } | null>(null);
  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    try {
      const data = await apiRequest<Detail>(`/agents/hitl/threads/${encodeURIComponent(id)}`, { signal });
      if (signal?.aborted) return;
      setDetail(data);
      if (data.thread.status !== "expired") {
        const checkpoints = await apiRequest<HitlHistoryResponse>(`/agents/hitl/history?thread_id=${encodeURIComponent(id)}`, { signal });
        if (!signal?.aborted) setHistory(checkpoints);
      }
    } catch (caught) { if (!signal?.aborted) setNotice({ tone: "error", text: caught instanceof Error ? caught.message : "Run details could not be loaded." }); }
    finally { if (!signal?.aborted) setLoading(false); }
  }, [id]);
  useEffect(() => { const controller = new AbortController(); queueMicrotask(() => { if (!controller.signal.aborted) void load(controller.signal); }); return () => controller.abort(); }, [load]);
  async function decide(decision?: "approve" | "reject" | "edit", checkpointId?: string) {
    if (busy) return;
    setBusy(true); setNotice(null);
    const cleanReason = reason.trim();
    try {
      const payload = checkpointId
        ? {
            thread_id: id,
            checkpoint_id: checkpointId,
            ...(decision ? { decision } : {}),
            ...(decision === "edit" ? { edited_action: edit } : {}),
            ...(cleanReason ? { reason: cleanReason } : {})
          }
        : {
            thread_id: id,
            decision,
            ...(decision === "edit" ? { edited_action: edit } : {}),
            ...(cleanReason ? { reason: cleanReason } : {})
          };
      const result = await apiRequest<HitlResumeResponse>(checkpointId ? "/agents/hitl/rewind" : "/agents/hitl/resume", { method: "POST", body: JSON.stringify(payload) });
      setEdit("");
      setReason("");
      if (result.status === "awaiting_approval" && result.pending_approval) {
        const next = result.pending_approval;
        setDetail((current) =>
          current
            ? {
                ...current,
                thread: {
                  ...current.thread,
                  status: "awaiting_approval",
                  proposed_action: next.proposed_action,
                  tool_name: next.tool ?? current.thread.tool_name,
                  tool_input: next.tool_input,
                  risk_level: next.risk_level,
                  risk_explanation: next.risk_explanation ?? current.thread.risk_explanation
                }
              }
            : current
        );
      }
      setNotice({ tone: "success", text: `Run ${result.status.replaceAll("_", " ")}.` });
      await load(); onChanged();
    } catch (caught) { setNotice({ tone: "error", text: caught instanceof Error ? caught.message : "The action could not be applied." }); }
    finally { setBusy(false); }
  }
  async function remove() {
    if (busy) return;
    setBusy(true); setNotice(null);
    try { await apiRequest(`/agents/hitl/threads/${encodeURIComponent(id)}`, { method: "DELETE" }); onDeleted(); }
    catch (caught) { setNotice({ tone: "error", text: caught instanceof Error ? caught.message : "The run could not be deleted." }); setConfirmDelete(false); setBusy(false); }
  }
  const checkpoint = history?.checkpoints.find((item) => item.checkpoint_id === selectedCheckpoint);
  return <section className="workflow-panel thread-detail" aria-busy={loading || busy}>
    {notice && <Notice tone={notice.tone}>{notice.text}</Notice>}
    {loading && !detail && <p role="status">Opening run…</p>}
    {!loading && !detail && <Button onClick={() => void load()}>Try again</Button>}
    {detail && <>
      <div className="thread-detail__bar">
        <Button variant="ghost" disabled={loading || busy} onClick={() => void load()} icon={<RefreshCw size={15} />}>Refresh run</Button>
        <Button variant="ghost" className="saved-delete" disabled={busy} onClick={() => setConfirmDelete(true)} icon={<Trash2 size={15} />} aria-label="Delete run">Delete</Button>
      </div>
      {confirmDelete && <div className="saved-confirm" role="alertdialog" aria-labelledby="delete-run-title" aria-describedby="delete-run-text">
        <div><strong id="delete-run-title">Delete this run?</strong><p id="delete-run-text">{detail.thread.status === "awaiting_approval" ? "Its proposed action is never executed. " : ""}It leaves your list and can no longer be resumed or rewound. This can&apos;t be undone.</p></div>
        <div className="saved-confirm__actions">
          <Button variant="danger" disabled={busy} onClick={() => void remove()} icon={busy ? <LoaderCircle className="spin" size={15} /> : <Trash2 size={15} />}>{busy ? "Deleting…" : "Delete run"}</Button>
          <Button variant="secondary" autoFocus disabled={busy} onClick={() => setConfirmDelete(false)}>Keep it</Button>
        </div>
      </div>}
      <div className="result-heading"><h2>{detail.thread.request}</h2><span className="document-state">{detail.thread.status.replaceAll("_", " ")}</span></div>
      <p className="muted">{formatDateTime(detail.thread.updated_at)} · {detail.thread.risk_level ?? "Unknown"} risk{detail.thread.workflow_kind && detail.thread.workflow_kind !== "standalone" ? ` · ${detail.thread.workflow_kind} workflow${detail.thread.agent_name ? ` (${detail.thread.agent_name})` : ""}` : ""}{detail.thread.tool_name ? ` · tool: ${detail.thread.tool_name}` : ""}</p>
      {detail.thread.proposed_action && <pre className="run-payload">{detail.thread.proposed_action}</pre>}
      {detail.thread.status === "awaiting_approval" && <div className="approval-box"><h3>Waiting for your approval</h3><p>{detail.thread.risk_explanation || "Review the proposed action before continuing."}</p><label className="field">Reason (optional)<input type="text" value={reason} onChange={(event) => setReason(event.target.value)} disabled={busy} /></label><div className="decision-actions"><Button disabled={busy} onClick={() => void decide("approve")} icon={<Check size={16} />}>Approve</Button><Button variant="secondary" disabled={busy} onClick={() => void decide("reject")} icon={<X size={16} />}>Reject</Button></div><label className="field">{detail.thread.tool_name ? "Edit tool input" : "Edit action"}<textarea rows={3} value={edit} onChange={(event) => setEdit(event.target.value)} disabled={busy} /></label><Button variant="secondary" disabled={busy || !edit.trim()} onClick={() => void decide("edit")}>{detail.thread.tool_name ? "Approve edited input" : "Approve edited action"}</Button></div>}
      {detail.thread.result && <div className="agent-answer"><h3>Result</h3><p>{detail.thread.result}</p></div>}
      {detail.thread.status === "expired" ? <p className="muted">The time-travel window has ended. This run can no longer be resumed or rewound.</p> : <>
        <h3>Checkpoint timeline</h3>
        {history && history.checkpoints.length === 0 && <p className="muted">No checkpoints available.</p>}
        <ol className="run-timeline">{history?.checkpoints.map((item) => <li key={item.checkpoint_id}><button className="saved-row" aria-pressed={selectedCheckpoint === item.checkpoint_id} onClick={() => setSelectedCheckpoint(item.checkpoint_id)}><strong>Step {item.step} · {item.status ?? "Checkpoint"}</strong><small>{item.next.length ? `Next: ${item.next.join(", ")}` : "No pending nodes"}</small></button></li>)}</ol>
        {checkpoint && <section className="checkpoint-detail"><h3>Step {checkpoint.step}</h3><dl><dt>Checkpoint</dt><dd>{checkpoint.checkpoint_id}</dd><dt>Decision</dt><dd>{checkpoint.approval_decision ?? "None recorded"}</dd><dt>Risk</dt><dd>{checkpoint.risk_level ?? "Unknown"}</dd></dl><Button variant="secondary" disabled={busy} onClick={() => void decide(undefined, checkpoint.checkpoint_id)} icon={<RotateCcw size={16} />}>Rewind &amp; fork from here</Button>{checkpoint.next.includes("request_approval") && <div className="approval-box"><h4>What-if replay</h4><label className="field">Reason (optional)<input type="text" value={reason} onChange={(event) => setReason(event.target.value)} disabled={busy} /></label><div className="decision-actions"><Button disabled={busy} onClick={() => void decide("approve", checkpoint.checkpoint_id)} icon={<Check size={16} />}>Replay as approved</Button><Button variant="secondary" disabled={busy} onClick={() => void decide("reject", checkpoint.checkpoint_id)} icon={<X size={16} />}>Replay as rejected</Button></div><label className="field">{detail.thread.tool_name ? "Edit tool input" : "Edit action"}<textarea rows={2} value={edit} onChange={(event) => setEdit(event.target.value)} disabled={busy} /></label><Button variant="secondary" disabled={busy || !edit.trim()} onClick={() => void decide("edit", checkpoint.checkpoint_id)}>Replay with edit</Button></div>}</section>}
      </>}
      <details><summary>Run activity · {detail.events.length} events</summary><ul className="run-timeline">{detail.events.map((event) => <li key={event.id}><strong>{event.event}</strong><p className="muted">{formatDateTime(event.created_at)}{event.actor_email ? ` · ${event.actor_email}` : ""}</p></li>)}</ul></details>
    </>}
  </section>;
}
