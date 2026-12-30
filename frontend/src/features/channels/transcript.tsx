"use client";

import { useLayoutEffect, useRef } from "react";

import { Button } from "@/components/ui/button";
import { MessageContent } from "@/features/chat/message-content";
import type { UnsavedTurn } from "@/hooks/use-channels";
import { useModelLabels } from "@/hooks/use-model-labels";
import { authorLabel, avatarLetter, citationLine, isNearBottom, type ChannelCitation, type ChannelMessage } from "@/lib/channels";
import type { ChannelFailure } from "@/lib/channels";
import { viewSources } from "@/lib/document-sources";
import { formatDateTime } from "@/lib/format";

type Props = {
  messages: ChannelMessage[];
  hasMore: boolean;
  loadingEarlier: boolean;
  earlierFailure: ChannelFailure | null;
  onLoadEarlier: () => Promise<boolean>;
  /** The question this person has just sent and is waiting on. */
  pending: string | null;
  /** This person's address, to name their pending question. */
  me: string | null;
  unsaved: UnsavedTurn[];
};

/** The source lines under an answer: file, page or location, version. A channel keeps no excerpts. The passages the answer cites
 *  are its sources; ones that were only searched are kept apart under their own label, each with the number the answer uses. */
function Sources({ citations }: { citations: ChannelCitation[] }) {
  const view = viewSources(citations);
  if (!view.listed.length) return null;
  const lines = (slots: typeof view.listed) => <ul>{slots.map(({ number, source }) => <li key={number}>{citationLine(source, number - 1)}</li>)}</ul>;
  return (
    <div className="citations channel-sources">
      <strong>{view.heading}</strong>
      {view.note && <p className="citations-note">{view.note}</p>}
      {lines(view.listed)}
      {view.alsoSearched.length > 0 && (
        <details className="citations-more">
          <summary>Also searched, not cited in the answer ({view.alsoSearched.length})</summary>
          {lines(view.alsoSearched)}
        </details>
      )}
    </div>
  );
}

function Time({ value }: { value: string }) {
  const text = formatDateTime(value);
  return text ? <time dateTime={value} title={text}>{text}</time> : null;
}

function Question({ email, at, children }: { email: string | null; at?: string; children: string }) {
  return (
    <article className="message message--user">
      <span className="message-avatar" aria-hidden="true">{avatarLetter(email)}</span>
      <div>
        <div className="channel-meta"><strong>{authorLabel(email)}</strong>{at && <Time value={at} />}</div>
        <p>{children}</p>
      </div>
    </article>
  );
}

function Answer({ model, at, citations, labelOf, children }: { model: string | null; at?: string; citations: ChannelCitation[]; labelOf: (name: string) => string; children: string }) {
  return (
    <article className="message message--assistant">
      <span className="message-avatar" aria-hidden="true">A</span>
      <div>
        <div className="channel-meta"><strong>Answer</strong>{model && <small>{labelOf(model)}</small>}{at && <Time value={at} />}</div>
        <MessageContent text={children} />
        <Sources citations={citations} />
      </div>
    </article>
  );
}

/** The messages of a channel, oldest first and newest at the bottom.
 *
 *  The end stays in view as messages arrive, unless the reader has scrolled up: then they are left where they are. Asking
 *  brings the reader to the end (their own question is the thing they want to see). Older messages put in front do not
 *  move what the reader was looking at. */
export function Transcript({ messages, hasMore, loadingEarlier, earlierFailure, onLoadEarlier, pending, me, unsaved }: Props) {
  const labelOf = useModelLabels();
  const box = useRef<HTMLDivElement>(null);
  const stick = useRef(true);
  const anchor = useRef<{ height: number; top: number } | null>(null);
  const firstSeq = messages[0]?.seq ?? 0;
  const asking = pending !== null;
  const tail = `${messages[messages.length - 1]?.seq ?? 0}:${unsaved.length}`;

  // Only a change at the end of the list (a new message, a question sent) moves the view.
  useLayoutEffect(() => {
    const element = box.current;
    if (asking) stick.current = true;
    if (element && stick.current) element.scrollTop = element.scrollHeight;
  }, [tail, asking]);

  useLayoutEffect(() => {
    const element = box.current;
    const before = anchor.current;
    if (!element || !before) return;
    element.scrollTop = before.top + (element.scrollHeight - before.height);
    anchor.current = null;
  }, [firstSeq]);

  async function loadEarlier() {
    const element = box.current;
    if (element) anchor.current = { height: element.scrollHeight, top: element.scrollTop };
    if (!(await onLoadEarlier())) anchor.current = null;
  }

  return (
    <div className="message-list" ref={box} onScroll={() => { if (box.current) stick.current = isNearBottom(box.current); }} role="log" aria-live="polite" aria-label="Channel messages">
      {hasMore && (
        <div className="channel-earlier">
          <Button variant="secondary" disabled={loadingEarlier} onClick={() => void loadEarlier()}>{loadingEarlier ? "Loading…" : "Load earlier messages"}</Button>
          {earlierFailure && <p className="chat-error" role="alert">{earlierFailure.message}</p>}
        </div>
      )}
      {messages.map((message) => (
        message.role === "user"
          ? <Question key={message.seq} email={message.author_email} at={message.created_at}>{message.content}</Question>
          : <Answer key={message.seq} model={message.model} at={message.created_at} citations={message.citations} labelOf={labelOf}>{message.content}</Answer>
      ))}
      {unsaved.map((turn) => (
        <div key={`unsaved-${turn.key}`} className="channel-unsaved">
          <Question email={me}>{turn.question}</Question>
          <Answer model={turn.model} citations={turn.citations} labelOf={labelOf}>{turn.answer}</Answer>
          <p className="channel-note channel-note--warn" role="status">This answer was not saved in the channel, so the other members cannot see it. Copy it now if you need it.</p>
        </div>
      ))}
      {pending !== null && (
        <div aria-busy="true">
          <Question email={me}>{pending}</Question>
          <article className="message message--assistant">
            <span className="message-avatar" aria-hidden="true">A</span>
            <div><div className="channel-meta"><strong>Answer</strong></div><p>Searching this workspace&apos;s documents… <span className="typing"><i /><i /><i /></span></p></div>
          </article>
        </div>
      )}
    </div>
  );
}
