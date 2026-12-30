"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

// Measuring needs the real layout, so it runs before paint in the browser; on the server there is nothing to measure.
const useBeforePaint = typeof window === "undefined" ? useEffect : useLayoutEffect;

export type ActiveBox = { left: number; width: number };

/** Where the chosen item of a row of choices is, for a highlight or an underline that glides to it. ``selector`` finds the chosen
 *  element inside the row; ``key`` changes whenever the choice does. ``box`` is null until it has been measured (the first paint, or a
 *  browser or a test with no layout), so the chosen item has to show it is chosen by itself until then. ``ready`` turns true one frame
 *  after the first measurement: moves are animated only from then on, so the highlight does not slide in from the corner. The row is
 *  watched, so a font that loads late or a window that is resized moves the highlight with it. */
export function useActiveBox<E extends HTMLElement>(selector: string, key: unknown) {
  const ref = useRef<E>(null);
  const [box, setBox] = useState<ActiveBox | null>(null);
  const [ready, setReady] = useState(false);

  const measure = useCallback(() => {
    const chosen = ref.current?.querySelector<HTMLElement>(selector);
    const next = chosen && chosen.offsetWidth > 0 ? { left: chosen.offsetLeft, width: chosen.offsetWidth } : null;
    setBox((current) => (current?.left === next?.left && current?.width === next?.width ? current : next));
  }, [selector]);

  useBeforePaint(() => { measure(); }, [key, measure]);

  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    observer?.observe(element);
    const frame = window.requestAnimationFrame(() => setReady(true));
    return () => { observer?.disconnect(); window.cancelAnimationFrame(frame); };
  }, [measure]);

  return { ref, box, ready };
}
