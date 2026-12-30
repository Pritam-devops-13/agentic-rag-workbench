"use client";

import { useId, useState } from "react";

import { Button } from "@/components/ui/button";

export type RoleOption = { key: string; label: string };

type Props = {
  /** The accessible name of the select, e.g. "Role of Ana on workspace Finance". */
  label: string;
  options: RoleOption[];
  /** The role as it is saved now; null is "no role". */
  value: string | null;
  /** Offer a "no role" option under this name (saving it removes the role). Leave out where a role cannot be empty. */
  noneLabel?: string;
  busy?: boolean;
  /** Extra explanation, shown as a tooltip and read out after the name; not visible text. */
  hint?: string;
  /** Called only when Save is pressed. Resolves true when the change was stored; false keeps the choice staged. */
  onSave: (role: string | null) => Promise<boolean>;
};

/** A role dropdown that only STAGES a choice: nothing is sent until Save is pressed, and Cancel puts the saved role back. */
export function StagedRoleSelect({ label, options, value, noneLabel, busy = false, hint, onSave }: Props) {
  const hintId = useId();
  const [staged, setStaged] = useState<string | null | undefined>(undefined);
  const dirty = staged !== undefined && staged !== value;
  const shown = dirty ? staged : value;
  // A role the list does not know (a custom one) still has to be shown rather than silently replaced.
  const known = shown === null || options.some((option) => option.key === shown);

  async function save() {
    if (!dirty) return;
    const stored = await onSave(staged ?? null);
    if (stored) setStaged(undefined);
  }

  return (
    <span className="role-staged">
      <select
        aria-label={label}
        title={hint}
        aria-describedby={hint ? hintId : undefined}
        value={shown ?? ""}
        disabled={busy}
        aria-busy={busy || undefined}
        onChange={(event) => setStaged(event.target.value === "" ? null : event.target.value)}
      >
        {noneLabel !== undefined && <option value="">{noneLabel}</option>}
        {!known && shown !== null && <option value={shown}>{shown}</option>}
        {options.map((option) => <option key={option.key} value={option.key}>{option.label}</option>)}
      </select>
      {hint && <span id={hintId} className="sr-only">{hint}</span>}
      {dirty && (
        <>
          <small className="role-staged__note" role="status">Unsaved change</small>
          <Button type="button" disabled={busy} aria-label={`Save: ${label}`} onClick={() => void save()}>Save</Button>
          <Button type="button" variant="ghost" disabled={busy} aria-label={`Cancel: ${label}`} onClick={() => setStaged(undefined)}>Cancel</Button>
        </>
      )}
    </span>
  );
}
