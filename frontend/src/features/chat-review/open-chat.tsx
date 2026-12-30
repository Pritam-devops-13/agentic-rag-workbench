"use client";

import { ArrowLeft, LoaderCircle, ShieldAlert } from "lucide-react";
import { useId, useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { useOpenedChat } from "@/hooks/use-chat-review";
import { CONFIRM_TEXT, type ReviewAction } from "@/lib/chat-review";

type Props<T> = {
  /** The endpoint that reads the chat. It is not called until the person has said Continue: reading it is logged. */
  path: string;
  action: ReviewAction;
  /** Whose chat it is, so the person knows what they are about to open. */
  owner: string;
  onClose: () => void;
  children: (chat: T) => ReactNode;
};

/** Opening somebody's chat in three steps: say that it will be logged and ask, then read it, then show it. Meant to live
 *  under a `key` of the chat's path, so choosing another chat asks again. */
export function OpenChat<T>({ path, action, owner, onClose, children }: Props<T>) {
  const titleId = useId();
  const [confirmed, setConfirmed] = useState(false);
  const { chat, loading, failure, retry } = useOpenedChat<T>(confirmed ? path : null, action);

  if (!confirmed) {
    return (
      <section className="review-confirm" role="group" aria-labelledby={titleId}>
        <h2 id={titleId}><ShieldAlert size={18} aria-hidden="true" /> Open this chat?</h2>
        <p className="muted">Chat of {owner}</p>
        <p>{CONFIRM_TEXT}</p>
        <div className="review-confirm__buttons">
          <Button onClick={() => setConfirmed(true)}>Continue</Button>
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
        </div>
      </section>
    );
  }

  return (
    <section className="review-open" aria-label={`Chat of ${owner}`}>
      <div><Button variant="ghost" onClick={onClose} icon={<ArrowLeft size={15} />}>Back to the list</Button></div>
      {failure ? (
        <div className="empty-state empty-state--small" role="alert">
          <h3>The chat could not be shown</h3>
          <p>{failure.message}</p>
          {(failure.kind === "unavailable" || failure.kind === "other") && <Button variant="secondary" onClick={retry}>Try again</Button>}
        </div>
      ) : loading || chat === null ? (
        <p role="status" className="review-loading"><LoaderCircle className="spin" size={16} aria-hidden="true" /> Opening the chat…</p>
      ) : (
        children(chat)
      )}
    </section>
  );
}
