"use client";

import { useId } from "react";

import { AUTO } from "@/hooks/use-chat-models";

type Props = {
  models: string[];
  /** The selected model name, or AUTO. Null while the list is loading. */
  choice: string | null;
  onChoice: (value: string) => void;
  /** Offer "Auto" as the first option (agent chat). */
  auto?: boolean;
  disabled?: boolean;
  /** Shown beside the picker, for example why it is locked. */
  note?: string;
  /** What to call a model on screen (its provider's id when it has one). */
  labelOf?: (name: string) => string;
};

/** Which model answers. Hidden while there is nothing to choose between. */
export function ModelPicker({ models, choice, onChoice, auto = false, disabled = false, note, labelOf = (name) => name }: Props) {
  const id = useId();
  if (choice === null || models.length < 2) return null;
  return (
    <div className="model-picker">
      <label htmlFor={id}>Model</label>
      <select id={id} value={choice} onChange={(event) => onChoice(event.target.value)} disabled={disabled}>
        {auto && <option value={AUTO}>Auto (by question)</option>}
        {models.map((name) => <option key={name} value={name}>{labelOf(name)}</option>)}
      </select>
      {note && <small>{note}</small>}
    </div>
  );
}
