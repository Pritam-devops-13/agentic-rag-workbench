"use client";

import { ClipboardList, LoaderCircle, Play } from "lucide-react";
import { useId, useState } from "react";

import { Button } from "@/components/ui/button";
import { MAX_QUESTIONS, describeEvaluationJob, isActive, parseQuestions } from "@/lib/agent-evaluation";
import type { AgentEvaluation, Job } from "@/lib/types";

import { EvaluationCard } from "./evaluation-card";

type Props = {
  name: string;
  version: number;
  /** The version live now, which this one is compared with; null when this one is the live one. */
  comparedWith: number | null;
  /** The latest recorded evaluation of this version. */
  evaluation: AgentEvaluation | null | undefined;
  /** The evaluation job for this version, if one was started or is running. */
  job: Job | null;
  starting: boolean;
  error: string | null;
  /** True when the server refuses to make a version live without a good evaluation (or a recorded reason). */
  gated?: boolean;
  onStart: (questions: string[]) => void;
  onLoadRecent: () => Promise<string[]>;
  onClose: () => void;
};

/** Run a version and the live one on the same questions and see how they compare, before promoting. It is a background
 *  job (minutes on a local model), so this shows its progress and the result when it ends. */
export function EvaluatePanel({ name, version, comparedWith, evaluation, job, starting, error, gated = false, onStart, onLoadRecent, onClose }: Props) {
  const id = useId();
  const [text, setText] = useState("");
  const [loading, setLoading] = useState(false);
  const questions = parseQuestions(text);
  const running = job !== null && isActive(job);
  const tooMany = questions.length > MAX_QUESTIONS;

  async function loadRecent() {
    setLoading(true);
    try {
      const found = await onLoadRecent();
      if (found.length) setText(found.join("\n"));
    } finally {
      setLoading(false);
    }
  }

  return (
    <section className="eval-panel" aria-label={`Evaluate version ${version} of ${name}`}>
      <div className="section-heading">
        <h4>Evaluate v{version}{comparedWith !== null ? ` against the live v${comparedWith}` : ""}</h4>
        <Button variant="ghost" onClick={onClose}>Close</Button>
      </div>
      <p className="muted">
        {comparedWith !== null ? `Each question is answered by v${version} and by v${comparedWith}` : `Each question is answered by v${version}`}, and a judge model grades the answers. It runs in the background and can take several minutes.
        {gated
          ? "This server asks for a good evaluation before a version goes live: a version that is not good enough needs a reason, which is recorded, to be promoted anyway."
          : "A lower score only warns you; it never blocks a promotion."}
      </p>
      <div className="field">
        <label htmlFor={`${id}-questions`}>Questions, one per line (up to {MAX_QUESTIONS})</label>
        <textarea id={`${id}-questions`} rows={5} value={text} onChange={(event) => setText(event.target.value)} disabled={running || starting} />
      </div>
      <div className="workflow-form__footer">
        <Button variant="secondary" onClick={() => void loadRecent()} disabled={running || starting || loading} icon={loading ? <LoaderCircle className="spin" size={15} /> : <ClipboardList size={15} />}>Load recent questions</Button>
        <span className={tooMany ? "chat-error" : "muted"}>{questions.length} {questions.length === 1 ? "question" : "questions"}{tooMany ? `, the most is ${MAX_QUESTIONS}` : ""}</span>
        <Button onClick={() => onStart(questions)} disabled={!questions.length || tooMany || running || starting} icon={starting ? <LoaderCircle className="spin" size={16} /> : <Play size={16} />}>{running ? "Evaluating…" : "Evaluate"}</Button>
      </div>
      {error && <p className="chat-error" role="alert">{error}</p>}
      {job && (running || job.state !== "COMPLETED") && (
        <p role="status" className={job.state === "FAILED" || job.state === "CANCELLED" ? "chat-error" : "muted"}>{describeEvaluationJob(job)}</p>
      )}
      {evaluation ? <EvaluationCard version={version} evaluation={evaluation} /> : !running && <p className="muted">Version {version} has not been evaluated yet.</p>}
    </section>
  );
}
