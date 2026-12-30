"use client";

import { Bot, UserRound } from "lucide-react";

import { MessageContent } from "@/features/chat/message-content";
import { AnswerSources } from "@/features/documents/answer-sources";
import { type DocumentTurn, usageLine } from "@/lib/document-chat";
import { styleLabel } from "@/lib/reply-style";

/** A question about documents and its answer as two blocks, the way the chat shows a turn: the question in a tinted card under
 *  "You asked", the answer in a white card under "Answer", with the sources it stands on inside that card. Each block has its own
 *  label, icon and surface, so the reader never has to work out where the question stops and the response starts. Under the
 *  answer is what it used, as in the chat: "gpt-6-luna · Precise · 123 tokens (80 sent, 43 written) · 2.1s", leaving out what the
 *  server did not report (no style is named for the standard answer). A note follows when the answer is not whole or the model did
 *  not take a setting. `labelOf` turns the model's name into the label the model picker shows. */
export function DocumentAnswer({ turn, labelOf }: { turn: DocumentTurn; labelOf?: (name: string) => string }) {
  const stats = [turn.model ? (labelOf ? labelOf(turn.model) : turn.model) : null, turn.style ? styleLabel(turn.style) : null, usageLine(turn.usage)].filter(Boolean).join(" · ");
  return (
    <div className="rag-answer">
      <article className="rag-turn rag-turn--question" aria-label="You asked">
        <span className="rag-turn__avatar" aria-hidden="true"><UserRound size={16} /></span>
        <div className="rag-turn__body">
          <span className="rag-turn__label">You asked</span>
          <p className="rag-turn__question">{turn.question}</p>
          {/* What a follow-up left out, filled in from the conversation: shown so the person can see what the search was for. */}
          {turn.understoodAs && <small className="rag-turn__understood">Understood as: {turn.understoodAs}</small>}
        </div>
      </article>
      <article className="rag-turn rag-turn--answer" aria-label="Answer">
        <span className="rag-turn__avatar" aria-hidden="true"><Bot size={17} /></span>
        <div className="rag-turn__body">
          <span className="rag-turn__label">Answer</span>
          <MessageContent text={turn.answer} />
          {stats && <small className="rag-turn__stats">{stats}</small>}
          {turn.notes.map((note) => <small className="rag-turn__note" role="status" key={note}>{note}</small>)}
          <AnswerSources citations={turn.citations} />
        </div>
      </article>
    </div>
  );
}
