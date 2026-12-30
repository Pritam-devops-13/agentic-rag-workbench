"use client";

import { LoaderCircle, ShieldAlert } from "lucide-react";
import { useId, useState } from "react";

import { Button } from "@/components/ui/button";
import { apiRequest } from "@/lib/api";
import { DELETE_CONFIRM_TEXT, describeReviewError, orgChatDeletePath, type ReviewFailure } from "@/lib/chat-review";

type Props = {
  conversationId: string;
  title: string;
  /** Whose chat it is, so the administrator knows what they are about to delete. */
  owner: string;
  /** Called once the server has deleted it (and logged that it did). */
  onDeleted: () => void;
};

/** An administrator deleting the chat they have open: a button, then a confirmation that says what it does, then the call.
 *  The server logs the deletion first; if it cannot, nothing is deleted and its words are shown. */
export function DeleteChat({ conversationId, title, owner, onDeleted }: Props) {
  const headingId = useId();
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<ReviewFailure | null>(null);

  async function remove() {
    setBusy(true);
    setFailure(null);
    try {
      await apiRequest<void>(orgChatDeletePath(conversationId), { method: "DELETE" });
      onDeleted();
    } catch (caught) {
      setFailure(describeReviewError(caught, "org-delete"));
      setBusy(false);
    }
  }

  if (!asking) {
    return (
      <div className="review-delete">
        <Button variant="danger" onClick={() => setAsking(true)}>Delete this chat</Button>
      </div>
    );
  }

  return (
    <section className="review-confirm review-delete" role="group" aria-labelledby={headingId}>
      <h2 id={headingId}><ShieldAlert size={18} aria-hidden="true" /> Delete this chat?</h2>
      <p className="muted">{title || "Untitled chat"}, chat of {owner}</p>
      <p>{DELETE_CONFIRM_TEXT}</p>
      {failure && <p className="chat-error" role="alert">{failure.message}</p>}
      <div className="review-confirm__buttons">
        <Button variant="danger" onClick={() => void remove()} disabled={busy}>
          {busy ? <><LoaderCircle className="spin" size={15} aria-hidden="true" /> Deleting…</> : "Delete permanently"}
        </Button>
        <Button variant="ghost" onClick={() => { setAsking(false); setFailure(null); }} disabled={busy}>Cancel</Button>
      </div>
    </section>
  );
}
