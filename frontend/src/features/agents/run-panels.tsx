"use client";

import { Check, Clock3, RotateCcw, ShieldCheck, X } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { apiRequest } from "@/lib/api";
import type { HitlHistoryResponse, HitlProposeResponse, HitlResumeResponse } from "@/lib/types";

export { AgentChat as AgentPanel } from "@/features/agents/agent-chat";

export function HitlPanel() {
  const [request, setRequest] = useState("");
  const [threadId, setThreadId] = useState<string | null>(null);
  const [proposal, setProposal] = useState<HitlProposeResponse | null>(null);
  const [history, setHistory] = useState<HitlHistoryResponse | null>(null);
  const [edit, setEdit] = useState("");
  const [result, setResult] = useState<HitlResumeResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function propose(event: React.FormEvent) {
    event.preventDefault();
    const value = request.trim();
    if (!value || busy) return;
    setBusy(true); setError(null); setProposal(null); setResult(null); setHistory(null);
    try { const response = await apiRequest<HitlProposeResponse>("/agents/hitl/propose", { method: "POST", body: JSON.stringify({ request: value }) }); setProposal(response); setThreadId(response.thread_id); }
    catch (caught) { setError(caught instanceof Error ? caught.message : "The HITL proposal could not be created."); }
    finally { setBusy(false); }
  }

  async function resume(nextDecision: "approve" | "reject" | "edit" | undefined, checkpointId?: string) {
    if (!threadId || busy) return;
    setBusy(true); setError(null);
    try {
      const path = checkpointId ? "/agents/hitl/rewind" : "/agents/hitl/resume";
      const body = checkpointId ? { thread_id: threadId, checkpoint_id: checkpointId } : { thread_id: threadId, decision: nextDecision, edited_action: nextDecision === "edit" ? edit : undefined };
      const response = await apiRequest<HitlResumeResponse>(path, { method: "POST", body: JSON.stringify(body) }); setResult(response); setProposal((current) => current ? { ...current, status: response.status } : current); await loadHistory(threadId);
    } catch (caught) { setError(caught instanceof Error ? caught.message : "The HITL decision could not be applied."); }
    finally { setBusy(false); }
  }

  async function loadHistory(id = threadId) {
    if (!id) return;
    try { setHistory(await apiRequest<HitlHistoryResponse>(`/agents/hitl/history?thread_id=${encodeURIComponent(id)}`)); }
    catch (caught) { setError(caught instanceof Error ? caught.message : "The thread history could not be loaded."); }
  }

  const waiting = Boolean(proposal && !result && !proposal.final_answer);
  return <section className="workflow-panel hitl-panel">
    <div className="workflow-panel__intro"><div className="summary-icon summary-icon--violet"><ShieldCheck size={19} /></div><div><h2>Run with human approval</h2><p>Propose an action, approve or edit it, then inspect and rewind the LangGraph checkpoint history.</p></div></div>
    <form className="workflow-form" onSubmit={(event) => void propose(event)}><label className="field">Action or request<textarea value={request} onChange={(event) => setRequest(event.target.value)} rows={4} maxLength={12000} placeholder="For example: prepare a deployment plan and ask me before applying changes…" disabled={busy} /></label><div className="workflow-form__footer"><span>Low-risk actions may be auto-approved; higher-risk actions pause here.</span><Button type="submit" disabled={!request.trim() || busy} icon={<ShieldCheck size={16} />}>{busy ? "Working…" : "Propose action"}</Button></div></form>
    {error && <p className="chat-error" role="alert">{error}</p>}
    {proposal && <div className="hitl-result"><div className="result-heading"><div><span className="eyebrow">Thread {proposal.thread_id.slice(0, 8)}</span><h2>{proposal.status.replaceAll("_", " ")}</h2></div><span className={`risk-pill risk-pill--${proposal.risk_level}`}>{proposal.risk_level || "unknown"} risk</span></div><p className="proposal-copy">{proposal.question || proposal.proposed_action}</p>{waiting && <><div className="decision-actions"><Button onClick={() => void resume("approve")} disabled={busy} icon={<Check size={16} />}>Approve</Button><Button variant="secondary" onClick={() => void resume("reject")} disabled={busy} icon={<X size={16} />}>Reject</Button></div><label className="field">Edit action before approval<textarea value={edit} onChange={(event) => setEdit(event.target.value)} rows={2} placeholder="Optional replacement action" /></label><Button variant="secondary" onClick={() => void resume("edit")} disabled={busy || !edit.trim()} icon={<Check size={16} />}>Approve edited action</Button></>}{(proposal.final_answer || result?.final_answer) && <div className="agent-answer"><strong>Result</strong><p>{proposal.final_answer || result?.final_answer}</p></div>}<div className="history-toolbar"><Button variant="ghost" onClick={() => void loadHistory()} disabled={busy || !threadId} icon={<Clock3 size={16} />}>Load checkpoints</Button>{threadId && <code>{threadId}</code>}</div>{history && <div className="checkpoint-list"><strong>Checkpoint timeline</strong>{history.checkpoints.map((checkpoint) => <div className="checkpoint-row" key={checkpoint.checkpoint_id}><span><b>Step {checkpoint.step}</b><small>{checkpoint.status || "checkpoint"} · {checkpoint.approval_decision || "replayable"}</small></span><Button variant="ghost" onClick={() => void resume(undefined, checkpoint.checkpoint_id)} disabled={busy} icon={<RotateCcw size={15} />}>Rewind here</Button></div>)}</div>}</div>}
  </section>;
}

