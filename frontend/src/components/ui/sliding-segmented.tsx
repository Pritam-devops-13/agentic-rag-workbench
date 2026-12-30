"use client";

import { useActiveBox } from "@/hooks/use-active-box";

export type SegmentOption<T extends string> = { value: T; label: string };

type Props<T extends string> = {
  /** What the group is, for assistive technology ("Period"). */
  label: string;
  options: ReadonlyArray<SegmentOption<T>>;
  value: T;
  onChange: (value: T) => void;
  disabled?: boolean;
};

/** A row of choices with one chosen, where the highlight glides to the one you press instead of jumping. The buttons are ordinary
 *  buttons that say whether they are pressed, so it works from the keyboard and reads correctly aloud; the moving highlight is only
 *  decoration. Until the highlight has been measured the chosen button is highlighted itself (see ``useActiveBox``), and a person who
 *  asks for reduced motion gets no movement at all (the stylesheet turns every transition off). */
export function SlidingSegmented<T extends string>({ label, options, value, onChange, disabled = false }: Props<T>) {
  const { ref, box, ready } = useActiveBox<HTMLDivElement>('button[aria-pressed="true"]', value);
  return (
    <div ref={ref} className={`segmented segmented--slide${box ? " has-pill" : ""}${ready ? " is-ready" : ""}`} role="group" aria-label={label}>
      {box && <span className="segmented__pill" aria-hidden="true" style={{ width: box.width, transform: `translateX(${box.left}px)` }} />}
      {options.map((option) => (
        <button key={option.value} type="button" disabled={disabled} aria-pressed={value === option.value} className={value === option.value ? "is-active" : ""} onClick={() => onChange(option.value)}>{option.label}</button>
      ))}
    </div>
  );
}
