"use client";

import { ClipboardCheck, FlaskConical, Rocket, Undo2 } from "lucide-react";
import { Fragment, useState } from "react";

import { Button } from "@/components/ui/button";
import { evaluationLine, needsAttention } from "@/lib/agent-evaluation";
import type { RegistryAgentVersion } from "@/lib/types";

import { PromoteConfirm } from "./promote-confirm";

type Props = {
  name: string;
  versions: RegistryAgentVersion[];
  busy: boolean;
  /** ``overrideReason`` comes only with a version the server's evaluation gate would refuse, and says why it goes live anyway. */
  onPromote: (version: number, overrideReason?: string) => void;
  /** Open this version in the try-it panel. */
  onTry: (version: number) => void;
  /** Open the evaluation of this version. Omitted for someone who may not run evaluations. */
  onEvaluate?: (version: number) => void;
  /** The version whose evaluation is running now, if any. */
  evaluating?: number | null;
};

/** An organization's own agent, version by version: which one is live, which is waiting on staging, and the ways to
 *  try one or make it live. Making a version live is one step the person has to confirm. */
export function VersionsPanel({ name, versions, busy, onPromote, onTry, onEvaluate, evaluating = null }: Props) {
  const [confirming, setConfirming] = useState<number | null>(null);
  const live = versions.find((item) => item.production)?.version ?? 0;
  const ordered = [...versions].sort((a, b) => b.version - a.version);

  return (
    <section className="versions" aria-label={`Versions of ${name}`}>
      <h3>Versions</h3>
      <table className="people-table versions__table">
        <thead>
          <tr><th scope="col">Version</th><th scope="col">State</th><th scope="col">Evaluation</th><th scope="col"><span className="sr-only">Actions</span></th></tr>
        </thead>
        <tbody>
          {ordered.map((item) => {
            // An older version is a rollback only if the server is not gating it: with the gate on, a lower number that was never live
            // gets a ``gate`` and is promoted like any other. (With the gate off there is no way to tell, so the number decides.)
            const rollback = !item.production && item.version < live && item.gate == null;
            const verb = rollback ? "Roll back to" : "Promote";
            const asking = confirming === item.version;
            // A version the server's gate would refuse needs room for its reasons and a text box, which the Actions cell
            // (narrow, right-aligned) does not have: its confirmation opens as a row of its own under the version.
            const wide = asking && item.gate != null && !item.gate.passed;
            const confirmation = (
              <PromoteConfirm
                version={item.version}
                evaluation={item.evaluation}
                gate={item.gate}
                busy={busy}
                onConfirm={(reason) => { setConfirming(null); if (reason) onPromote(item.version, reason); else onPromote(item.version); }}
                onCancel={() => setConfirming(null)}
              />
            );
            return (
              <Fragment key={item.version}>
                <tr>
                  <td><strong>v{item.version}</strong></td>
                  <td>
                    {item.production && <span className="document-state">Live</span>}
                    {item.staging && <span className="document-state document-state--draft">Staging</span>}
                    {!item.production && !item.staging && <span className="muted">Earlier version</span>}
                    {item.promotion?.outcome === "overridden" && item.promotion.override_reason && (
                      <small className="versions__note" title={`${item.promotion.by ? `By ${item.promotion.by}. ` : ""}${item.promotion.reasons.join(" ")}`}>
                        {item.production ? "Made live" : "Was made live"} past the evaluation gate on {item.promotion.at.slice(0, 10)}: {item.promotion.override_reason}
                      </small>
                    )}
                  </td>
                  <td>
                    {evaluating === item.version ? <span className="muted">Evaluating…</span> : item.evaluation ? (
                      <span className={needsAttention(item.evaluation) ? "eval-line eval-line--warn" : "eval-line"}>
                        {evaluationLine(item.evaluation)}
                        {item.evaluation.out_of_date.length > 0 ? <small> · out of date</small> : item.evaluation.warnings.length > 0 ? <small> · warning</small> : null}
                      </span>
                    ) : <span className="muted">Not evaluated</span>}
                  </td>
                  <td className="people-table__actions">
                    {onEvaluate && <Button variant="ghost" onClick={() => onEvaluate(item.version)} disabled={busy} icon={<ClipboardCheck size={15} />} aria-label={`Evaluate version ${item.version}`}>Evaluate</Button>}
                    <Button variant="ghost" onClick={() => onTry(item.version)} disabled={busy} icon={<FlaskConical size={15} />} aria-label={`Try version ${item.version}`}>Try</Button>
                    {!item.production && (asking ? (
                      wide ? null : <span role="group" aria-label={`Confirm making version ${item.version} live`} className="versions__confirm">{confirmation}</span>
                    ) : (
                      <Button variant="secondary" onClick={() => setConfirming(item.version)} disabled={busy} icon={rollback ? <Undo2 size={15} /> : <Rocket size={15} />} aria-label={`${verb} version ${item.version}`}>{rollback ? "Roll back" : "Promote"}</Button>
                    ))}
                  </td>
                </tr>
                {wide && (
                  <tr className="versions__confirm-row">
                    <td colSpan={4}>
                      <div className="studio-confirm" role="group" aria-label={`Confirm making version ${item.version} live`}>{confirmation}</div>
                    </td>
                  </tr>
                )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
      <p className="muted">A new version waits on staging and runs for nobody until it is made live. Try it first, then promote it, or roll back to an earlier version at any time.</p>
    </section>
  );
}
