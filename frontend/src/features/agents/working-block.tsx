"use client";

import { ArrowRightLeft, Bot, BookOpen, Calculator, CalendarDays, Check, ChevronRight, CircleAlert, Globe, LoaderCircle, Route, ShieldCheck, Wrench, type LucideIcon } from "lucide-react";
import { useState } from "react";

import { currentLabel, summaryLine, type AgentRun, type AgentStep, type ToolStep } from "@/lib/agent-stream";

const TOOL_ICON: Record<string, LucideIcon> = { calculator: Calculator, date: CalendarDays, lookup: BookOpen, web_search: Globe };
const TOOL_TITLE: Record<string, string> = { calculator: "Calculator", date: "Today's date", lookup: "Look up a term", web_search: "Search the web" };

export const toolTitle = (tool: string): string => TOOL_TITLE[tool] ?? tool;
const shorten = (value: string, length: number): string => (value.length <= length ? value : `${value.slice(0, length)}…`);
const STATUS = { running: "Running", done: "Done", error: "Failed" } as const;

/** One tool call, as a compact card in the flow of the answer: its name, what went in, and a status that goes from a spinner to a tick
 *  (or a cross). Open it to see the input and the result in full. A failed tool says so, and shows what it said. */
export function ToolCard({ step }: { step: ToolStep }) {
  const Icon = TOOL_ICON[step.tool] ?? Wrench;
  return (
    <details className={`tool-card tool-card--${step.state}`}>
      <summary>
        <span className="tool-card__icon" aria-hidden="true"><Icon size={15} /></span>
        <strong>{toolTitle(step.tool)}</strong>
        {step.input && <code className="tool-card__args">{shorten(step.input, 48)}</code>}
        {step.state === "done" && step.output && <span className="tool-card__result">→ {shorten(step.output, 48)}</span>}
        <span className="tool-card__status" role="img" aria-label={STATUS[step.state]}>
          {step.state === "running" ? <LoaderCircle size={15} className="spin" /> : step.state === "done" ? <Check size={15} /> : <CircleAlert size={15} />}
        </span>
      </summary>
      <dl className="tool-card__body">
        <div><dt>Input</dt><dd><pre>{step.input || "(none)"}</pre></dd></div>
        <div><dt>{step.state === "error" ? "Error" : "Result"}</dt><dd><pre>{step.output ?? (step.state === "running" ? "Waiting for the tool…" : "(no result)")}</pre></dd></div>
      </dl>
    </details>
  );
}

function StepLine({ step, labelOf }: { step: AgentStep; labelOf: (name: string) => string }) {
  switch (step.kind) {
    case "route":
      return <li className="step-line"><span className="step-line__icon" aria-hidden="true"><Route size={15} /></span>Routed to <strong>{labelOf(step.model)}</strong> as a {step.task_type || "general"} question</li>;
    case "agent":
      return <li className="step-line"><span className="step-line__icon" aria-hidden="true"><Bot size={15} /></span>Agent <strong>{step.agent}</strong>{step.version !== null && <small> v{step.version}</small>} took it</li>;
    case "handoff":
      return <li className="step-line"><span className="step-line__icon" aria-hidden="true"><ArrowRightLeft size={15} /></span><strong>{step.source}</strong> handed over to <strong>{step.target}</strong>{step.note && <small className="step-line__note">“{shorten(step.note, 120)}”</small>}</li>;
    case "tool":
      return <li><ToolCard step={step} /></li>;
    case "approval": {
      const statusText = step.state === "waiting" ? "waiting for approval" : step.state;
      return (
        <li className="step-line">
          <span className="step-line__icon" aria-hidden="true"><ShieldCheck size={15} /></span>
          Approval for <strong>{step.tool ? toolTitle(step.tool) : "action"}</strong> ({step.risk_level} risk) · {statusText}
        </li>
      );
    }
    default:
      return null;
  }
}

/** What the agent is doing, in the order it happened. While it runs the block is open and says what it is doing now, with the time;
 *  when it is done it folds into one line ("Worked in 4.8s · used 2 tools") that opens on request. A person's own choice to open or
 *  close it is kept. The full trace the API returns is inside, for anyone debugging. */
export function WorkingBlock({ run, seconds, labelOf = (name) => name }: { run: AgentRun; seconds: number; labelOf?: (name: string) => string }) {
  const [chosen, setChosen] = useState<boolean | null>(null);
  const running = run.status === "running";
  const waitingApproval = run.status === "awaiting_approval";
  const open = chosen ?? (running || waitingApproval);
  const visible = run.steps.filter((step) => step.kind !== "stage");
  const time = `${seconds < 10 ? seconds.toFixed(1) : Math.round(seconds)}s`;
  return (
    <div className={`working working--${run.status}`}>
      <button type="button" className="working__head" aria-expanded={open} onClick={() => setChosen(!open)}>
        <span className="working__icon" aria-hidden="true">{running ? <LoaderCircle size={16} className="spin" /> : waitingApproval ? <ShieldCheck size={16} /> : run.status === "done" ? <Check size={16} /> : <CircleAlert size={16} />}</span>
        <span className="working__label">{running || waitingApproval ? currentLabel(run) : summaryLine(run, seconds)}</span>
        {running && <span className="working__time" aria-hidden="true">{time}</span>}
        <ChevronRight size={16} className="working__chevron" aria-hidden="true" />
      </button>
      {open && (
        <div className="working__body">
          {visible.length === 0
            ? <p className="muted working__none">{running ? "Getting started…" : "No tools were needed."}</p>
            : <ol className="working__steps" aria-label="What the agent did">{visible.map((step, index) => <StepLine key={step.kind === "tool" ? `tool-${step.id}` : `${step.kind}-${index}`} step={step} labelOf={labelOf} />)}</ol>}
          {run.result && run.result.trace.length > 0 && (
            <details className="working__trace"><summary>Full trace · {run.result.trace.length} steps</summary><ol>{run.result.trace.map((line, index) => <li key={`${index}-${line}`}>{line}</li>)}</ol></details>
          )}
        </div>
      )}
    </div>
  );
}
