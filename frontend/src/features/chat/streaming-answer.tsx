"use client";

import { useEffect, useLayoutEffect, useState } from "react";

import { MessageContent } from "@/features/chat/message-content";
import { useSmoothedText } from "@/hooks/use-smoothed-text";
import { waitLabel } from "@/lib/wait-label";

/** An assistant answer as it streams in. `text` is everything received so far; what is painted is paced (see
 *  hooks/use-smoothed-text.ts) so a burst glides instead of jumping. `live` marks an answer that arrived by streaming
 *  in this visit, `settled` that the stream has ended: once the last character is showing, `onRevealed` says so, and the
 *  page stops treating the answer as live (so opening the chat again later does not replay it). `onGrow` runs after each
 *  paint-affecting change, before the browser paints, so the page can keep the newest text in view. */
export function StreamingAnswer({ text, live, settled, onGrow, onRevealed }: { text: string; live: boolean; settled: boolean; onGrow: () => void; onRevealed: () => void }) {
  const { visible, caughtUp } = useSmoothedText(text, live);
  useLayoutEffect(() => { onGrow(); }, [visible, onGrow]);
  useEffect(() => { if (live && settled && caughtUp) onRevealed(); }, [live, settled, caughtUp, onRevealed]);
  return <MessageContent text={visible} />;
}

/** Shown next to the typing dots while an answer has not started: how long the wait has been, once it is long enough to
 *  matter. Hidden from screen readers, which would otherwise hear a new number every second. */
export function ElapsedWait() {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const started = Date.now();
    const timer = window.setInterval(() => setSeconds((Date.now() - started) / 1000), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const label = waitLabel(seconds);
  return label ? <span className="typing-wait" aria-hidden="true">{label}</span> : null;
}
