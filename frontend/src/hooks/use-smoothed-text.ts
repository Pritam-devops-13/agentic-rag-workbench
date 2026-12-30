"use client";

import { useEffect, useRef, useState } from "react";

import { revealStep } from "@/lib/smooth-text";

function prefersReducedMotion(): boolean {
  return typeof window !== "undefined" && (window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false);
}

/** The part of a streaming answer to show now (`visible`), and whether all of `text` is showing (`caughtUp`).
 *
 *  `animate` is read once, when the text first appears: an answer that streams in is paced (lib/smooth-text.ts), one
 *  that is already whole, such as an old conversation being opened, is shown at once, and so is everything for a person
 *  who asked their system for reduced motion. After that the pacing carries on until the text is all showing, even if
 *  `animate` turns false meanwhile (the stream ending must not cut the last second short). */
export function useSmoothedText(text: string, animate: boolean): { visible: string; caughtUp: boolean } {
  const [smooth] = useState(() => animate && !prefersReducedMotion());
  const [shown, setShown] = useState(() => (smooth ? 0 : text.length));
  const shownRef = useRef(shown);

  useEffect(() => {
    if (!smooth) return;
    let frame = 0;
    let last: number | null = null;
    const tick = (now: number) => {
      const dt = last === null ? 16 : Math.min(now - last, 100); // a hidden tab pauses frames; do not jump on return
      last = now;
      const next = revealStep(shownRef.current, text, dt);
      if (next !== shownRef.current) {
        shownRef.current = next;
        setShown(next);
      }
      if (next < text.length) frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [text, smooth]);

  if (!smooth) return { visible: text, caughtUp: true };
  const upTo = Math.min(shown, text.length);
  return { visible: text.slice(0, upTo), caughtUp: upTo >= text.length };
}
