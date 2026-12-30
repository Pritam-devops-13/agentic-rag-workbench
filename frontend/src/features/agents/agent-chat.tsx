"use client";

import { Bot, Check, CircleStop, Eraser, RotateCcw, Send, ShieldCheck, Sparkles, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { CopyButton } from "@/components/ui/copy-button";
import { WorkingBlock } from "@/features/agents/working-block";
import { BookmarkButton, BookmarksPanel, BookmarksToggle } from "@/features/bookmarks/bookmarks-panel";
import { MessageContent } from "@/features/chat/message-content";
import { SourcesButton, SourcesPanel } from "@/features/chat/sources";
import { ReplyStylePicker } from "@/features/chat/chat-settings";
import { ModelPicker } from "@/features/chat/model-picker";
import { useBookmarks } from "@/hooks/use-bookmarks";
import { useChatModels } from "@/hooks/use-chat-models";
import { answeredBy, promptsUsed } from "@/lib/agent-run";
import { applyEvent, newRun, refusalMessage, resolveApproval, stopRun, stoppingRun, type AgentRun } from "@/lib/agent-stream";
import { ApiError, apiRequest, authenticatedFetch } from "@/lib/api";
import { answerStats } from "@/lib/answer-stats";
import { bookmarksEmptyText, excerptOf, questionSeqFromDone } from "@/lib/bookmarks";
import { agentRequestFields, DEFAULT_AGENT_CHOICE, parseAgentChoice, styleLabel, type AgentStyleChoice } from "@/lib/reply-style";
import { sourcesFrom } from "@/lib/sources";
import { readEvents } from "@/lib/sse";
import type { HitlResumeResponse, PendingApproval, RegistryAgent } from "@/lib/types";

const AGENT_STYLE_KEY = "agent-reply-style";

/** Tasks that make the built-in agent reach for a tool, so a first-time visitor sees what the screen does. */
const EXAMPLES = ["What is 18% of 2,450, plus 75?", "What is today's date?", "What is LangGraph?"];

/** `seq` is where the server saved the question in the conversation, once the turn is done: what a bookmark points at. */
type Turn = { id: string; question: string; run: AgentRun; startedAt: number; endedAt: number | null; seq?: number };

const failure = (caught: unknown): string => (caught instanceof Error && caught.message ? caught.message : "The agent could not complete the run.");

/** Inline approval card shown when an agent pauses before running a risky or external tool. */
function InlineApprovalCard({
  pending,
  busy,
  error,
  onDecide
}: {
  pending: PendingApproval;
  busy: boolean;
  error: string | null;
  onDecide: (decision: "approve" | "reject" | "edit", editedAction?: string, reason?: string) => void;
}) {
  const [edit, setEdit] = useState(pending.tool_input_redacted ? "" : pending.tool_input);
  const [reason, setReason] = useState("");
  const canEdit = pending.allow_empty_edit === true || Boolean(edit.trim());
  const cleanReason = reason.trim() || undefined;
  return (
    <div className="approval-box" role="region" aria-label="Approval required">
      <div className="result-heading">
        <div>
          <span className="eyebrow">
            <ShieldCheck size={14} aria-hidden="true" /> Approval required
          </span>
          <h3>{pending.question}</h3>
        </div>
        <span className={`risk-pill risk-pill--${pending.risk_level}`}>{pending.risk_level || "medium"} risk</span>
      </div>
      {pending.risk_explanation && <p className="muted">{pending.risk_explanation}</p>}
      <pre className="run-payload">{pending.proposed_action}</pre>
      {pending.tool_input_redacted && (
        <p className="muted" role="note">
          Sensitive details in the original tool input were redacted for display. Enter the full replacement input to edit it, or click Approve to run the original input unchanged.
        </p>
      )}
      {error && <p className="chat-error" role="alert">{error}</p>}
      <label className="field">
        Reason (optional)
        <input type="text" value={reason} onChange={(event) => setReason(event.target.value)} disabled={busy} placeholder="Why are you approving or rejecting?" />
      </label>
      <div className="decision-actions">
        <Button disabled={busy} onClick={() => onDecide("approve", undefined, cleanReason)} icon={<Check size={16} />}>Approve</Button>
        <Button variant="secondary" disabled={busy} onClick={() => onDecide("reject", undefined, cleanReason)} icon={<X size={16} />}>Reject</Button>
      </div>
      <label className="field">
        {pending.tool ? "Edit tool input" : "Edit action"}
        <textarea rows={2} value={edit} onChange={(event) => setEdit(event.target.value)} disabled={busy} />
      </label>
      <Button variant="secondary" disabled={busy || !canEdit} onClick={() => onDecide("edit", edit, cleanReason)}>
        {pending.tool ? "Approve edited input" : "Approve edited action"}
      </Button>
    </div>
  );
}

/** One question and what came of it: the person's words, then the agent's work (live, then folded), then the answer. */
function TurnView({
  turn,
  onRetry,
  onDecide,
  approvalBusy,
  approvalError,
  busy,
  labelOf,
  marked,
  onBookmark,
  flash,
  sourcesOpen,
  onSources
}: {
  turn: Turn;
  onRetry: (question: string) => void;
  onDecide: (turnId: string, pending: PendingApproval, decision: "approve" | "reject" | "edit", editedAction?: string, reason?: string) => void;
  approvalBusy: boolean;
  approvalError: string | null;
  busy: boolean;
  labelOf: (name: string) => string;
  marked: boolean;
  onBookmark: (() => void) | null;
  flash: boolean;
  sourcesOpen: boolean;
  onSources: () => void;
}) {
  const { run } = turn;
  const running = run.status === "running";
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!running) return;
    const timer = window.setInterval(() => setNow(Date.now()), 100);
    return () => window.clearInterval(timer);
  }, [running]);
  const seconds = Math.max(0, ((turn.endedAt ?? now) - turn.startedAt) / 1000);
  const named = run.steps.find((step) => step.kind === "agent");
  const name = named && named.kind === "agent" ? named.agent : "Agent";
  const result = run.result;
  const style = result?.style ? styleLabel(result.style as AgentStyleChoice["style"]) : null;
  const sources = sourcesFrom(result?.sources);
  return (
    <article className={`agent-turn${flash ? " agent-turn--flash" : ""}`} id={turn.seq !== undefined ? `question-${turn.seq}` : undefined}>
      <div className="agent-turn__ask-row">
        {onBookmark && <BookmarkButton marked={marked} onToggle={onBookmark} />}
        <div className="agent-turn__ask"><p>{turn.question}</p></div>
      </div>
      <div className="agent-turn__reply">
        <span className="agent-turn__avatar" aria-hidden="true"><Bot size={17} /></span>
        <div className="agent-turn__body">
          <strong className="agent-turn__name">{name}</strong>
          <WorkingBlock run={run} seconds={seconds} labelOf={labelOf} />
          {run.status === "awaiting_approval" && run.pendingApproval && (
            <InlineApprovalCard
              key={`${run.pendingApproval.thread_id}:${run.pendingApproval.tool ?? ""}:${run.pendingApproval.proposed_action ?? ""}:${run.steps.length}`}
              pending={run.pendingApproval}
              busy={approvalBusy}
              error={approvalError}
              onDecide={(decision, edited, reason) => onDecide(turn.id, run.pendingApproval as PendingApproval, decision, edited, reason)}
            />
          )}
          {result && run.status === "done" && (
            <>
              <div className={result.status === "rejected" || result.status === "failed" ? "agent-error agent-error--stopped" : "agent-answer"} role={result.status === "failed" ? "alert" : result.status === "rejected" ? "status" : undefined}><MessageContent text={result.final_answer} /></div>
              {sources.length > 0 && <SourcesButton sources={sources} open={sourcesOpen} onToggle={onSources} controls="agent-sources-panel" />}
              <div className="agent-turn__meta">
                {answeredBy(result) && <small>Answered by {answeredBy(result)}</small>}
                {promptsUsed(result) && <small>Prompts: {promptsUsed(result)}</small>}
                {style && <small>Reply style: {style}</small>}
                {(result.input_redactions ?? 0) > 0 && <small role="status">Personal details in your message were replaced before it was sent to the agent.</small>}
                {answerStats(result, labelOf) && <small>{answerStats(result, labelOf)}</small>}
              </div>
              <div className="agent-turn__actions">
                <CopyButton text={result.final_answer} />
                <Button variant="ghost" onClick={() => onRetry(turn.question)} disabled={busy} icon={<RotateCcw size={14} />}>Run again</Button>
              </div>
            </>
          )}
          {run.status === "cancelled" && (
            <div className="agent-error agent-error--stopped" role="status">
              <MessageContent text={run.error ?? ""} />
              <Button variant="secondary" onClick={() => onRetry(turn.question)} disabled={busy} icon={<RotateCcw size={14} />}>Run again</Button>
            </div>
          )}
          {run.status === "error" && (
            <div className="agent-error" role="alert">
              <MessageContent text={run.error ?? ""} />
              <Button variant="secondary" onClick={() => onRetry(turn.question)} disabled={busy} icon={<RotateCcw size={14} />}>Try again</Button>
            </div>
          )}
        </div>
      </div>
    </article>
  );
}

/** The agent screen as a conversation: ask in the box below, watch the agent work (which tool it used, with what, and what came
 *  back) while it runs, and read the answer under it. Follow-up questions continue the same saved conversation. */
export function AgentChat({ onApprovalChanged }: { onApprovalChanged?: () => void } = {}) {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [question, setQuestion] = useState("");
  const [running, setRunning] = useState(false);
  const [approvalBusyFor, setApprovalBusyFor] = useState<string | null>(null);
  const [approvalErrorFor, setApprovalErrorFor] = useState<Record<string, string>>({});
  // "agent" is the built-in agent, "auto" lets the supervisor choose, anything else is the name of a library agent.
  const [agent, setAgent] = useState("agent");
  const [library, setLibrary] = useState<RegistryAgent[]>([]);
  // Auto lets the server route each question by intent; a named model overrides that. An agent that names its own model keeps it.
  const models = useChatModels({ storageKey: "agent-model", auto: true });
  const pinned = library.find((item) => item.name === agent)?.model ?? null;
  // How the final answer should read. "Agent's own" (the start) changes nothing; the choice is remembered in this browser, apart from
  // chat's, so a style chosen for chat never overrides an agent without being asked.
  const [replyStyle, setReplyStyle] = useState<AgentStyleChoice>(DEFAULT_AGENT_CHOICE);
  useEffect(() => {
    queueMicrotask(() => { try { setReplyStyle(parseAgentChoice(window.localStorage.getItem(AGENT_STYLE_KEY))); } catch { /* blocked storage */ } });
  }, []);
  function chooseStyle(next: AgentStyleChoice) {
    setReplyStyle(next);
    try { window.localStorage.setItem(AGENT_STYLE_KEY, JSON.stringify(next)); } catch { /* a convenience only */ }
  }

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const list = await apiRequest<RegistryAgent[]>("/agents");
        if (!cancelled && Array.isArray(list)) setLibrary(list);
      } catch {
        // Without the library the screen still runs the built-in agent, so there is nothing to report.
      }
    })();
    return () => { cancelled = true; };
  }, []);

  // The saved conversation the next question continues, learnt from the first answer.
  const [conversationId, setConversationId] = useState<string | null>(null);
  // Bookmarks: the questions marked in this conversation, kept with it on the server. An agent conversation is always saved.
  const bookmarks = useBookmarks(conversationId);
  const [bookmarksOpen, setBookmarksOpen] = useState(false);
  // Which run's sources are open in the panel at the right (it shares its place with the bookmarks).
  const [sourcesFor, setSourcesFor] = useState<string | null>(null);
  const [flashSeq, setFlashSeq] = useState<number | null>(null);
  const flashTimer = useRef<number | null>(null);
  useEffect(() => () => { if (flashTimer.current) window.clearTimeout(flashTimer.current); }, []);
  function jumpToQuestion(seq: number) {
    const target = document.getElementById(`question-${seq}`);
    if (!target) return;
    followRef.current = false; // the person chose where to read: a running agent must not pull them away
    if (typeof target.scrollIntoView === "function") target.scrollIntoView({ block: "center", behavior: "smooth" });
    setFlashSeq(seq);
    if (flashTimer.current) window.clearTimeout(flashTimer.current);
    flashTimer.current = window.setTimeout(() => setFlashSeq(null), 1600);
    if (window.matchMedia?.("(max-width: 760px)").matches) setBookmarksOpen(false); // on a phone the panel covers the question
  }
  const abortRef = useRef<AbortController | null>(null);
  // The run being watched: its turn, and what a stop needs to name it (set by the stream's first event).
  const liveRef = useRef<{ id: string; runId: string | null; cancellable: boolean } | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const followRef = useRef(true);
  useEffect(() => () => abortRef.current?.abort(), []);
  // Follow the newest step, unless the person has scrolled up to read something earlier.
  useEffect(() => {
    const box = scrollRef.current;
    if (box && followRef.current) box.scrollTop = box.scrollHeight;
  }, [turns]);

  const openSources = sourcesFrom(turns.find((turn) => turn.id === sourcesFor)?.run.result?.sources);

  const change = (id: string, edit: (turn: Turn) => Turn) => setTurns((current) => current.map((turn) => (turn.id === id ? edit(turn) : turn)));

  async function ask(text: string) {
    const value = text.trim();
    if (!value || running) return;
    const id = crypto.randomUUID();
    followRef.current = true;
    setTurns((current) => [...current, { id, question: value, run: newRun(), startedAt: Date.now(), endedAt: null }]);
    setQuestion("");
    setRunning(true);
    const controller = new AbortController();
    abortRef.current = controller;
    liveRef.current = { id, runId: null, cancellable: false };
    const body = {
      question: value,
      ...(conversationId ? { conversation_id: conversationId } : { save_history: true }),
      ...(agent === "agent" ? {} : { agent }),
      ...(models.model && !pinned ? { model: models.model } : {}),
      ...agentRequestFields(replyStyle)
    };
    try {
      const response = await authenticatedFetch("/chat/agent/stream", { method: "POST", signal: controller.signal, headers: { Accept: "text/event-stream" }, body: JSON.stringify(body) });
      if (!response.ok) {
        // Refused before the run began (a guardrail, a limit): what it says is shown, not "the connection closed".
        let payload: unknown = null;
        try { payload = await response.json(); } catch { /* not JSON */ }
        throw new Error(refusalMessage(payload, `The agent could not run (HTTP ${response.status}).`));
      }
      if (!response.body) throw new Error("The agent returned no response stream.");
      await readEvents(response.body, ({ event, data }) => {
        if (event === "run" && typeof data.run_id === "string" && liveRef.current?.id === id) liveRef.current = { id, runId: data.run_id, cancellable: data.cancellable === true };
        if (event === "approval_required") onApprovalChanged?.();
        if (event === "done" && typeof data.conversation_id === "string" && data.history_saved === true) setConversationId(data.conversation_id);
        change(id, (turn) => ({ ...turn, seq: event === "done" ? questionSeqFromDone(data) ?? turn.seq : turn.seq, run: applyEvent(turn.run, event, data) }));
      });
      // The stream ended with neither an answer nor an error: the connection dropped.
      change(id, (turn) => ({ ...turn, run: stopRun(turn.run, "The connection closed before the agent finished.") }));
    } catch (caught) {
      const stopped = caught instanceof DOMException && caught.name === "AbortError";
      change(id, (turn) => ({ ...turn, run: stopRun(turn.run, stopped ? "Stopped. The agent may still finish on the server." : failure(caught)) }));
    } finally {
      change(id, (turn) => ({ ...turn, endedAt: Date.now() }));
      setRunning(false);
      abortRef.current = null;
      liveRef.current = null;
    }
  }

  /** Stop: ask the server to end the run before its next step and keep listening for how it ended. Without a run the server can stop
   *  (or once a stop is already on its way, or if it could not be sent), this closes the stream, as it always did. */
  async function stop() {
    const live = liveRef.current;
    const alreadyAsked = turns.find((turn) => turn.id === live?.id)?.run.stopping === true;
    if (!live || !live.cancellable || !live.runId || alreadyAsked) { abortRef.current?.abort(); return; }
    change(live.id, (turn) => ({ ...turn, run: stoppingRun(turn.run) }));
    try {
      await apiRequest(`/chat/agent/runs/${live.runId}/stop`, { method: "POST" });
    } catch (caught) {
      // 404: the run has just ended on its own, and its own last event is on the way. Anything else: the stop did not take.
      if (!(caught instanceof ApiError && caught.status === 404)) abortRef.current?.abort();
    }
  }

  async function decideApproval(turnId: string, pending: PendingApproval, decision: "approve" | "reject" | "edit", editedAction?: string, reason?: string) {
    if (approvalBusyFor) return;
    setApprovalBusyFor(turnId);
    setApprovalErrorFor((current) => {
      const next = { ...current };
      delete next[turnId];
      return next;
    });
    try {
      const response = await apiRequest<HitlResumeResponse>("/agents/hitl/resume", {
        method: "POST",
        body: JSON.stringify({
          thread_id: pending.thread_id,
          decision,
          ...(decision === "edit" ? { edited_action: editedAction ?? "" } : {}),
          ...(reason ? { reason } : {})
        })
      });
      if (response.conversation_id && response.message_seq != null) setConversationId(response.conversation_id);
      change(turnId, (turn) => ({
        ...turn,
        seq: response.message_seq != null ? response.message_seq : turn.seq,
        endedAt: response.status === "awaiting_approval" ? null : Date.now(),
        run: resolveApproval(turn.run, response, decision)
      }));
      onApprovalChanged?.();
    } catch (caught) {
      setApprovalErrorFor((current) => ({ ...current, [turnId]: failure(caught) }));
    } finally {
      setApprovalBusyFor(null);
    }
  }

  function newConversation() {
    setTurns([]);
    setSourcesFor(null);
    setConversationId(null);
    setQuestion("");
  }

  return (
    <section className="agent-chat" aria-label="Agent chat">
      <div className="agent-chat__bar">
        {library.length > 0 && <label className="agent-chat__pick">Agent<select value={agent} onChange={(event) => setAgent(event.target.value)} disabled={running}><option value="agent">Built-in agent</option><option value="auto">Auto: the supervisor chooses</option>{library.map((item) => <option key={item.name} value={item.name}>{item.name} (v{item.version})</option>)}</select></label>}
        <ModelPicker models={models.models} choice={models.choice} onChoice={models.choose} labelOf={models.labelOf} auto disabled={running || pinned !== null} note={pinned ? `This agent always uses ${models.labelOf(pinned)}.` : undefined} />
        <details className="agent-style">
          <summary>How should it answer? <strong>{styleLabel(replyStyle.style)}</strong></summary>
          <div className="agent-style__body"><ReplyStylePicker value={replyStyle} onChange={chooseStyle} agent /></div>
        </details>
        <BookmarksToggle open={bookmarksOpen} count={bookmarks.items.length} onToggle={() => { setBookmarksOpen((open) => !open); setSourcesFor(null); }} controls="agent-bookmarks-panel" />
        {turns.length > 0 && <Button variant="ghost" onClick={newConversation} disabled={running} icon={<Eraser size={16} />}>New conversation</Button>}
      </div>

      <div className="agent-chat__scroll" ref={scrollRef} role="log" aria-label="Agent conversation" aria-relevant="additions" onScroll={(event) => { const box = event.currentTarget; followRef.current = box.scrollHeight - box.scrollTop - box.clientHeight < 80; }}>
        {turns.length === 0
          ? <div className="agent-chat__empty"><span aria-hidden="true"><Sparkles size={26} /></span><h2>What should the agent work on?</h2><p>It picks tools when it needs them, and you can watch each step as it happens.</p><div className="agent-chat__examples">{EXAMPLES.map((example) => <button key={example} type="button" onClick={() => void ask(example)}>{example}</button>)}</div></div>
          : turns.map((turn) => <TurnView key={turn.id} turn={turn} busy={running} labelOf={models.labelOf} onRetry={(text) => void ask(text)} onDecide={(turnId, pending, decision, edited, reason) => void decideApproval(turnId, pending, decision, edited, reason)} approvalBusy={approvalBusyFor === turn.id} approvalError={approvalErrorFor[turn.id] ?? null} marked={bookmarks.has(turn.seq)} flash={turn.seq !== undefined && turn.seq === flashSeq} sourcesOpen={sourcesFor === turn.id} onSources={() => { setSourcesFor((current) => (current === turn.id ? null : turn.id)); setBookmarksOpen(false); }} onBookmark={turn.seq !== undefined && conversationId ? () => { const seq = turn.seq as number; if (bookmarks.has(seq)) void bookmarks.remove(seq); else void bookmarks.add(seq, excerptOf(turn.question)); } : null} />)}
      </div>

      <form className="agent-composer" noValidate onSubmit={(event) => { event.preventDefault(); void ask(question); }}>
        <textarea value={question} onChange={(event) => setQuestion(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); event.currentTarget.form?.requestSubmit(); } }} rows={2} maxLength={12000} aria-label="Task" placeholder="Ask the agent to plan, investigate, or work something out…" disabled={running} />
        <div>
          <span>{conversationId ? "Continuing this conversation · " : "Saved to your conversation history · "}Enter to send</span>
          {running
            ? <Button type="button" variant="secondary" onClick={() => void stop()} icon={<CircleStop size={17} />}>{turns.at(-1)?.run.stopping ? "Close now" : "Stop"}</Button>
            : <Button type="submit" disabled={!question.trim()} icon={<Send size={17} />} aria-label="Run agent">Run agent</Button>}
        </div>
      </form>
      {sourcesFor && openSources.length > 0 && <SourcesPanel id="agent-sources-panel" sources={openSources} onClose={() => setSourcesFor(null)} />}
      {bookmarksOpen && <BookmarksPanel id="agent-bookmarks-panel" items={bookmarks.items} emptyText={bookmarksEmptyText(true, true)} error={bookmarks.error} onJump={jumpToQuestion} onRemove={(seq) => void bookmarks.remove(seq)} onClose={() => setBookmarksOpen(false)} />}
    </section>
  );
}
