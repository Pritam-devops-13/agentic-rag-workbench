"use client";

import { LoaderCircle, Play } from "lucide-react";
import { useId, useState } from "react";

import { Button } from "@/components/ui/button";
import { CopyButton } from "@/components/ui/copy-button";
import { MessageContent } from "@/features/chat/message-content";
import { apiRequest } from "@/lib/api";
import { answeredBy, promptsUsed } from "@/lib/agent-run";
import { answerStats } from "@/lib/answer-stats";
import { consoleUrl, isConsoleConfigured } from "@/lib/consoles";
import type { ChatAgentResponse, RegistryAgentVersion } from "@/lib/types";

type Props = {
  name: string;
  /** What can be chosen besides the live version. Empty for someone who may only run what is live. */
  versions: RegistryAgentVersion[];
  /** The version to start on: "live", "staging" or a number as text. */
  choice: string;
  onChoice: (choice: string) => void;
};

/** Ask one agent a question, to see how a version behaves. Nothing is saved to the conversation history. */
export function TryPanel({ name, versions, choice, onChoice }: Props) {
  const id = useId();
  const [question, setQuestion] = useState("");
  const [result, setResult] = useState<ChatAgentResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const staging = versions.find((item) => item.staging);
  const ordered = [...versions].sort((a, b) => b.version - a.version);

  async function run(event: React.FormEvent) {
    event.preventDefault();
    const value = question.trim();
    if (!value || running) return;
    setRunning(true);
    setError(null);
    setResult(null);
    try {
      const body: Record<string, unknown> = { question: value, agent: name, save_history: false };
      if (choice !== "live") body.agent_version = choice;
      setResult(await apiRequest<ChatAgentResponse>("/chat/agent", { method: "POST", body: JSON.stringify(body) }));
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "The agent could not answer.");
    } finally {
      setRunning(false);
    }
  }

  return (
    <section className="try-panel" aria-label={`Try ${name}`}>
      <h3>Try it</h3>
      <form className="workflow-form" onSubmit={(event) => void run(event)}>
        {versions.length > 0 && (
          <div className="field">
            <label htmlFor={`${id}-version`}>Version to run</label>
            <select id={`${id}-version`} value={choice} onChange={(event) => onChoice(event.target.value)} disabled={running}>
              <option value="live">The live version</option>
              {staging && <option value="staging">Staging (v{staging.version})</option>}
              {ordered.map((item) => <option key={item.version} value={String(item.version)}>Version {item.version}{item.production ? " (live)" : ""}</option>)}
            </select>
          </div>
        )}
        <div className="field">
          <label htmlFor={`${id}-question`}>Question</label>
          <textarea id={`${id}-question`} rows={3} value={question} maxLength={12000} onChange={(event) => setQuestion(event.target.value)} disabled={running} />
        </div>
        <div className="workflow-form__footer">
          <span>Trying an agent is not saved to your conversation history.</span>
          <Button type="submit" disabled={!question.trim() || running} icon={running ? <LoaderCircle className="spin" size={16} /> : <Play size={16} />}>{running ? "Running…" : "Run"}</Button>
        </div>
      </form>
      {error && <p className="chat-error" role="alert">{error}</p>}
      {result && (
        <div className="agent-result">
          <div className="result-heading">
            <div><span className="eyebrow">Answered by</span><h4>{answeredBy(result) ?? result.agent}</h4>{promptsUsed(result) && <p className="muted">Prompts: {promptsUsed(result)}</p>}</div>
            <small>{answerStats(result)}</small>
          </div>
          <div className="agent-answer"><MessageContent text={result.final_answer} /></div>
          <RunDetails result={result} />
        </div>
      )}
    </section>
  );
}

/** What happened inside one run: its steps (copyable), the id of its MLflow trace, and a way to open MLflow when this
 *  installation knows where it is. */
export function RunDetails({ result }: { result: ChatAgentResponse }) {
  const steps = result.trace ?? [];
  const traceId = result.trace_id ?? null;
  const mlflow = isConsoleConfigured("mlflow") ? consoleUrl("mlflow") : null;
  return (
    <details className="run-details">
      <summary>Run details</summary>
      <div className="run-details__body">
        <div className="run-details__bar"><strong>Steps · {steps.length}</strong>{steps.length > 0 && <CopyButton text={steps.join("\n")} label="Copy steps" />}</div>
        {steps.length > 0 ? <ol className="run-details__steps">{steps.map((step, index) => <li key={`${index}-${step}`}>{step}</li>)}</ol> : <p className="muted">No steps were recorded for this run.</p>}
        {(traceId || mlflow) && (
          <div className="run-details__trace">
            {traceId && <><span>Trace <code>{traceId}</code></span><CopyButton text={traceId} label="Copy trace id" /></>}
            {mlflow && <a href={mlflow} target="_blank" rel="noreferrer">Open MLflow</a>}
          </div>
        )}
      </div>
    </details>
  );
}
