"use client";

import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { QUESTION_MAX, validQuestion } from "@/lib/channels";

type Props = {
  /** What the channel says the caller may do; false for someone who may read but not ask. */
  canAsk: boolean;
  /** A question is being answered. */
  busy: boolean;
  /** Sends the question. True when it was answered; on false the text goes back into the box. */
  onAsk: (question: string) => Promise<boolean>;
};

/** Where a question is typed. Enter sends, Shift + Enter starts a new line. */
export function AskBox({ canAsk, busy, onAsk }: Props) {
  const [draft, setDraft] = useState("");
  const field = useRef<HTMLTextAreaElement>(null);
  const wasBusy = useRef(false);
  const disabled = !canAsk || busy;
  const question = validQuestion(draft);

  // When the answer is in, the box is ready for the next question.
  useEffect(() => {
    if (wasBusy.current && !busy) field.current?.focus();
    wasBusy.current = busy;
  }, [busy]);

  async function send() {
    if (!question || disabled) return;
    setDraft("");
    const answered = await onAsk(question);
    // A question that did not get through is not lost; anything typed in the meantime is kept.
    if (!answered) setDraft((current) => current || question);
  }

  return (
    <form className="composer" onSubmit={(event) => { event.preventDefault(); void send(); }}>
      <textarea
        ref={field}
        value={draft}
        onChange={(event) => setDraft(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
            event.preventDefault();
            event.currentTarget.form?.requestSubmit();
          }
        }}
        rows={2}
        maxLength={QUESTION_MAX}
        aria-label="Ask a question about this workspace's documents"
        placeholder={canAsk ? "Ask a question about this workspace's documents…" : "You can read this channel but not ask in it."}
        disabled={disabled}
      />
      <div>
        <span>{canAsk ? "Answered from the workspace's documents, and visible to everyone in this channel. Enter to send · Shift + Enter for a new line" : "You can read this channel but not ask in it."}</span>
        <Button type="submit" disabled={disabled || !question}>{busy ? "Answering…" : "Ask"}</Button>
      </div>
    </form>
  );
}
