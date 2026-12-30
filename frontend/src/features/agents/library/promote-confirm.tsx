"use client";

import { useId, useState } from "react";

import { Button } from "@/components/ui/button";
import { OVERRIDE_REASON_MAX, OVERRIDE_REASON_MIN, evaluationLine, needsAttention, overrideReasonOf } from "@/lib/agent-evaluation";
import type { AgentEvaluation, AgentGate } from "@/lib/types";

type Props = {
  version: number;
  evaluation?: AgentEvaluation | null;
  /** Present while the server's evaluation gate is on and this version would be gated (see ``AgentGate``). */
  gate?: AgentGate | null;
  busy: boolean;
  /** ``overrideReason`` is given only when the version does not pass the gate and the person said why it goes live anyway. */
  onConfirm: (overrideReason?: string) => void;
  onCancel: () => void;
};

/** The step before a version is made live: how it was evaluated, and the buttons. When the server would refuse it (the gate is
 *  on and the version does not pass), it says why and asks for a reason, which the server records on the version; without one
 *  the button stays off. It is the inside of a confirmation: the caller supplies the container. */
export function PromoteConfirm({ version, evaluation, gate, busy, onConfirm, onCancel }: Props) {
  const id = useId();
  const [text, setText] = useState("");
  const blocked = gate != null && !gate.passed;
  const reason = overrideReasonOf(text);
  const length = text.trim().length;

  return (
    <>
      {evaluation ? (
        <span className={needsAttention(evaluation) ? "eval-line eval-line--warn" : "eval-line"}>
          Evaluation: {evaluationLine(evaluation)}
          {/* With the gate refusing, its reasons already say what is out of date and what is low. */}
          {!blocked && [...evaluation.warnings, ...evaluation.out_of_date].map((note) => <small key={note} className="versions__note">{note}</small>)}
        </span>
      ) : !blocked && <small className="versions__note">Not evaluated yet. You can still make it live.</small>}
      {blocked && (
        <div className="versions__gate" role="group" aria-label={`Version ${version} does not pass the evaluation gate`}>
          <strong>Version {version} does not pass this server&apos;s evaluation gate:</strong>
          <ul>{gate.reasons.map((item) => <li key={item}>{item}</li>)}</ul>
          <div className="field">
            <label htmlFor={`${id}-reason`}>Why make it live anyway? This is recorded on the version.</label>
            <textarea
              id={`${id}-reason`}
              rows={2}
              value={text}
              maxLength={OVERRIDE_REASON_MAX + 50}
              onChange={(event) => setText(event.target.value)}
              aria-describedby={`${id}-count`}
            />
            <small id={`${id}-count`} className={length > OVERRIDE_REASON_MAX ? "chat-error" : "muted"}>
              {length < OVERRIDE_REASON_MIN ? `At least ${OVERRIDE_REASON_MIN} characters (${length} so far).` : length > OVERRIDE_REASON_MAX ? `The most is ${OVERRIDE_REASON_MAX} characters (${length}).` : `${length} of ${OVERRIDE_REASON_MAX} characters.`}
            </small>
          </div>
        </div>
      )}
      <Button onClick={() => (blocked ? reason && onConfirm(reason) : onConfirm())} disabled={busy || (blocked && reason === null)}>
        {blocked ? `Make v${version} live anyway` : `Make v${version} live`}
      </Button>
      <Button variant="ghost" onClick={onCancel}>Cancel</Button>
    </>
  );
}
