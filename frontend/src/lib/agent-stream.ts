import type { ChatAgentResponse, HitlResumeResponse, PendingApproval } from "@/lib/types";

/** What an agent run looks like while it runs, built one event at a time from /chat/agent/stream. Pure: the screen only draws this.
 *  The steps follow the order in which things happened, as a chat shows its parts in order: where it was routed, which agent took
 *  it, each tool with what went in and what came out, a hand-off, then the answer. */

export type ToolStep = { kind: "tool"; id: number; tool: string; agent?: string; input: string; output?: string; state: "running" | "done" | "error" };
export type ApprovalStep = {
  kind: "approval";
  thread_id: string;
  agent: string | null;
  tool: string | null;
  tool_input: string;
  risk_level: string;
  state: "waiting" | "approved" | "rejected" | "edited";
};
export type AgentStep =
  | { kind: "route"; task_type: string; model: string; source: string }
  | { kind: "agent"; agent: string; version: number | null }
  | { kind: "stage"; stage: "choosing_tool" | "answering" }
  | ToolStep
  | ApprovalStep
  | { kind: "handoff"; source: string; target: string; note: string };

export type AgentRun = {
  /** "cancelled": the person stopped it and the server did (the run began no further step), as opposed to "error". */
  status: "running" | "awaiting_approval" | "done" | "error" | "cancelled";
  steps: AgentStep[];
  result: ChatAgentResponse | null;
  error: string | null;
  /** The server's id for this run, from its first event; what a stop names. */
  runId: string | null;
  /** Whether the server can stop it (it could record the run). When false, Stop only closes the stream, as it always did. */
  cancellable: boolean;
  /** A stop was sent and the run has not ended yet: it finishes the model call or tool it is in, then stops. */
  stopping: boolean;
  /** Populated when a tool call paused for human approval. */
  pendingApproval: PendingApproval | null;
};

export const newRun = (): AgentRun => ({ status: "running", steps: [], result: null, error: null, runId: null, cancellable: false, stopping: false, pendingApproval: null });

const text = (value: unknown): string => (typeof value === "string" ? value : value == null ? "" : String(value));

/** The run after one more event. An event it does not know is ignored, so a newer server never breaks an older screen. */
export function applyEvent(run: AgentRun, event: string, data: Record<string, unknown>): AgentRun {
  switch (event) {
    case "run":
      return typeof data.run_id === "string" ? { ...run, runId: data.run_id, cancellable: data.cancellable === true } : run;
    case "cancelled":
      return { ...run, status: "cancelled", error: text(data.message) || "Stopped at your request.", stopping: false, steps: closeTools(run.steps) };
    case "route":
      return { ...run, steps: [...run.steps, { kind: "route", task_type: text(data.task_type), model: text(data.model), source: text(data.source) }] };
    case "agent":
      return { ...run, steps: [...run.steps, { kind: "agent", agent: text(data.agent), version: typeof data.version === "number" ? data.version : null }] };
    case "stage":
      return data.stage === "choosing_tool" || data.stage === "answering" ? { ...run, steps: [...run.steps, { kind: "stage", stage: data.stage }] } : run;
    case "tool_call":
      return { ...run, steps: [...run.steps, { kind: "tool", id: Number(data.id), tool: text(data.tool), agent: data.agent ? text(data.agent) : undefined, input: text(data.input), state: "running" }] };
    case "tool_result": {
      const ok = data.ok !== false;
      return { ...run, steps: run.steps.map((step) => (step.kind === "tool" && step.id === Number(data.id) ? { ...step, output: text(data.output), state: ok ? ("done" as const) : ("error" as const) } : step)) };
    }
    case "handoff":
      return { ...run, steps: [...run.steps, { kind: "handoff", source: text(data.source), target: text(data.target), note: text(data.note) }] };
    case "approval_required": {
      const pending = data as unknown as PendingApproval;
      const already = run.steps.some((step) => step.kind === "approval" && step.thread_id === pending.thread_id && step.state === "waiting");
      return {
        ...run,
        status: "awaiting_approval",
        pendingApproval: pending,
        stopping: false,
        steps: already
          ? run.steps
          : [
              ...run.steps,
              {
                kind: "approval",
                thread_id: pending.thread_id,
                agent: pending.agent ?? null,
                tool: pending.tool ?? null,
                tool_input: pending.tool_input ?? "",
                risk_level: pending.risk_level ?? "medium",
                state: "waiting"
              }
            ]
      };
    }
    case "done": {
      const result = data as unknown as ChatAgentResponse;
      if (result.status === "awaiting_approval" && result.pending_approval) {
        const pending = result.pending_approval;
        const already = run.steps.some((step) => step.kind === "approval" && step.thread_id === pending.thread_id && step.state === "waiting");
        return {
          ...run,
          status: "awaiting_approval",
          result,
          pendingApproval: pending,
          stopping: false,
          steps: already
            ? run.steps
            : [
                ...run.steps,
                {
                  kind: "approval",
                  thread_id: pending.thread_id,
                  agent: pending.agent ?? null,
                  tool: pending.tool ?? null,
                  tool_input: pending.tool_input ?? "",
                  risk_level: pending.risk_level ?? "medium",
                  state: "waiting"
                }
              ]
        };
      }
      return { ...run, status: "done", result, pendingApproval: null, steps: closeTools(run.steps) };
    }
    case "error":
      return { ...run, status: "error", error: text(data.message) || "The agent could not complete the run.", steps: closeTools(run.steps) };
    default:
      return run;
  }
}

/** Apply a human approval response from POST /agents/hitl/resume back onto the inline agent run. */
export function resolveApproval(run: AgentRun, response: HitlResumeResponse, decision: "approve" | "reject" | "edit"): AgentRun {
  const stepState: ApprovalStep["state"] = decision === "reject" ? "rejected" : decision === "edit" ? "edited" : "approved";
  const updatedSteps = run.steps.map((step) => (step.kind === "approval" && step.state === "waiting" ? { ...step, state: stepState } : step));
  if (response.status === "awaiting_approval" && response.pending_approval) {
    const next = response.pending_approval;
    return {
      ...run,
      status: "awaiting_approval",
      pendingApproval: next,
      steps: [
        ...updatedSteps,
        {
          kind: "approval",
          thread_id: next.thread_id,
          agent: next.agent ?? null,
          tool: next.tool ?? null,
          tool_input: next.tool_input ?? "",
          risk_level: next.risk_level ?? "medium",
          state: "waiting"
        }
      ]
    };
  }
  const baseResult: ChatAgentResponse = run.result ?? {
    agent: run.pendingApproval?.agent ?? "agent",
    model: "",
    task_type: "",
    routing_model: null,
    routing_source: "",
    routing_tokens: 0,
    final_answer: response.final_answer,
    trace: [],
    retry_count: 0,
    total_tokens: 0
  };
  const finalStatus: ChatAgentResponse["status"] =
    response.status === "rejected" || response.status === "failed" ? response.status : "completed";
  return {
    ...run,
    status: "done",
    pendingApproval: null,
    result: {
      ...baseResult,
      final_answer: response.final_answer,
      status: finalStatus,
      thread_id: response.thread_id,
      pending_approval: null,
      total_tokens: baseResult.total_tokens + (response.total_tokens ?? 0),
      ...(response.trace_id ? { trace_id: response.trace_id } : {}),
      ...(response.conversation_id ? { conversation_id: response.conversation_id, history_saved: true } : {}),
      ...(response.message_seq != null ? { message_seq: response.message_seq } : {})
    },
    steps: updatedSteps
  };
}

/** A tool still "running" when the run ends never got its result (the run failed, or was stopped): it is shown as failed, not spinning. */
const closeTools = (steps: AgentStep[]): AgentStep[] => steps.map((step) => (step.kind === "tool" && step.state === "running" ? { ...step, state: "error" as const } : step));

/** What a refused request says, from the body of its 4xx: a plain `detail`, or the guardrails' `{ message, explanation }` (which is where
 *  the help a person in crisis is shown lives). Anything else gives `fallback`. */
export function refusalMessage(payload: unknown, fallback: string): string {
  if (typeof payload !== "object" || payload === null) return fallback;
  const detail = (payload as { detail?: unknown }).detail;
  if (typeof detail === "string" && detail) return detail;
  if (typeof detail === "object" && detail !== null) {
    const { message, explanation } = detail as { message?: unknown; explanation?: unknown };
    const parts = [message, explanation].filter((part): part is string => typeof part === "string" && part.length > 0);
    if (parts.length) return parts.join(" ");
  }
  return fallback;
}

/** The run ended without a reply: stopped by the person, or the connection dropped. */
export const stopRun = (run: AgentRun, reason: string): AgentRun => (run.status === "running" ? { ...run, status: "error", error: reason, stopping: false, steps: closeTools(run.steps) } : run);

/** The run once a stop has been sent: still running until the server says it ended. */
export const stoppingRun = (run: AgentRun): AgentRun => (run.status === "running" ? { ...run, stopping: true } : run);

export const tools = (run: AgentRun): ToolStep[] => run.steps.filter((step): step is ToolStep => step.kind === "tool");

/** What it is doing right now, in words, from the latest step. */
export function currentLabel(run: AgentRun): string {
  if (run.status === "awaiting_approval") {
    const tool = run.pendingApproval?.tool;
    return tool ? `Waiting for approval to use ${tool}…` : "Waiting for your approval…";
  }
  if (run.stopping) return "Stopping after the step it is on…";
  const last = run.steps.at(-1);
  if (!last) return "Starting…";
  switch (last.kind) {
    case "stage": return last.stage === "choosing_tool" ? "Choosing a tool…" : "Writing the answer…";
    case "tool": return last.state === "running" ? `Using ${last.tool}…` : "Thinking…";
    case "handoff": return `Handing over to ${last.target}…`;
    case "agent": return `${last.agent} is working…`;
    default: return "Working…";
  }
}

/** The line that replaces the live status when the run is over: "Worked for 4.8s · used 2 tools". */
export function summaryLine(run: AgentRun, seconds: number): string {
  const time = `${seconds < 10 ? seconds.toFixed(1) : Math.round(seconds)}s`;
  const used = tools(run).length;
  const usedText = used === 0 ? "" : ` · used ${used} ${used === 1 ? "tool" : "tools"}`;
  if (run.status === "awaiting_approval") return `Waiting for approval after ${time}${usedText}`;
  if (run.status === "error" || run.status === "cancelled") return `Stopped after ${time}${usedText}`;
  return `${used === 0 ? "Answered" : "Worked"} in ${time}${usedText}`;
}
