import { ExternalLink } from "lucide-react";

import { metricRows, runUrl } from "@/lib/agent-evaluation";
import { formatDateTime } from "@/lib/format";
import type { AgentEvaluation } from "@/lib/types";

type Props = { version: number; evaluation: AgentEvaluation };

/** What an evaluation found, for one version beside the version it was compared with, in plain figures. The
 *  per-question detail (each answer, grade and trace) stays in MLflow, one link away. */
export function EvaluationCard({ version, evaluation }: Props) {
  const rows = metricRows(evaluation);
  const link = runUrl(evaluation);
  const vs = evaluation.baseline_version;
  const compared = evaluation.baseline !== null && vs !== null;

  return (
    <div className="eval-card" role="group" aria-label={`Evaluation of version ${version}`}>
      <table className="people-table eval-card__table">
        <thead>
          <tr><th scope="col"><span className="sr-only">Measure</span></th><th scope="col">v{version}</th>{compared && <th scope="col">v{vs} (was live)</th>}</tr>
        </thead>
        <tbody>
          {rows.map((row) => <tr key={row.label}><th scope="row">{row.label}</th><td>{row.candidate}</td>{compared && <td>{row.baseline}</td>}</tr>)}
        </tbody>
      </table>
      {compared && <p className="muted">Question by question: v{version} did better on {evaluation.wins}, worse on {evaluation.losses}, about the same on {evaluation.ties}.</p>}
      {evaluation.warnings.length > 0 && <ul className="agent-warnings" aria-label="Warnings">{evaluation.warnings.map((text) => <li key={text}>{text}</li>)}</ul>}
      {evaluation.out_of_date.length > 0 && (
        <ul className="agent-warnings" aria-label="Out of date">
          <li><strong>This score may no longer apply.</strong></li>
          {evaluation.out_of_date.map((text) => <li key={text}>{text}</li>)}
        </ul>
      )}
      <p className="muted">
        Measured {formatDateTime(evaluation.finished_at)} on {evaluation.candidate.n} of {evaluation.planned} questions.{" "}
        {link && <a href={link} target="_blank" rel="noreferrer">Every answer, in MLflow <ExternalLink size={12} aria-hidden="true" /></a>}
      </p>
    </div>
  );
}
