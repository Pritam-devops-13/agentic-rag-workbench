"use client";

import { Check, LoaderCircle, X } from "lucide-react";
import { useId, useState } from "react";

import { Button } from "@/components/ui/button";
import { NOTE_MAX } from "@/lib/access-requests";

type Props = {
  /** What the request is, for the buttons' names. */
  summary: string;
  /** Whether any decision is in flight (this one or another): all buttons wait. */
  busy: boolean;
  /** Whether this request is the one in flight. */
  working: boolean;
  onDecide: (action: "approve" | "reject", note: string) => void;
};

/** Approve or reject one pending request, with a note the requester will see (optional). */
export function DecisionControls({ summary, busy, working, onDecide }: Props) {
  const id = useId();
  const [note, setNote] = useState("");
  return (
    <div className="request-decide">
      <label className="field" htmlFor={id}>
        <span>Note to the requester (optional)</span>
        <input id={id} value={note} maxLength={NOTE_MAX} disabled={busy} aria-label={`Note for ${summary}`} onChange={(event) => setNote(event.target.value)} />
      </label>
      <div className="request-decide__buttons">
        <Button disabled={busy} aria-label={`Approve ${summary}`} icon={working ? <LoaderCircle className="spin" size={16} /> : <Check size={16} />} onClick={() => onDecide("approve", note)}>Approve</Button>
        <Button variant="danger" disabled={busy} aria-label={`Reject ${summary}`} icon={<X size={16} />} onClick={() => onDecide("reject", note)}>Reject</Button>
      </div>
    </div>
  );
}
