"use client";

import { WhoPicker, WorkspacePicker } from "@/features/access/inspector-pickers";
import type { AccessDirectory } from "@/hooks/use-access-directory";
import type { ScreenState } from "@/lib/access-inspector";
import type { AccessMatrixSnapshot } from "@/lib/access-matrix";

type Props = { snapshot: AccessMatrixSnapshot; directory: AccessDirectory; state: ScreenState; onChange: (change: Partial<ScreenState>) => void };

/** What to check: people or groups, which workspaces, and one switch for showing what has no access. Everything chosen
 *  here goes straight into the address. */
export function InspectorControls({ snapshot, directory, state, onChange }: Props) {
  return (
    <div className="ao-controls">
      <WhoPicker directory={directory} selected={state.who} onChange={(who) => onChange({ who })} />
      <WorkspacePicker snapshot={snapshot} selected={state.projects} onChange={(projects) => onChange({ projects })} />
      <label className="ao-switch">
        <input type="checkbox" role="switch" checked={state.scope === "selected"} onChange={(event) => onChange({ scope: event.target.checked ? "selected" : "access" })} />
        <span className="ao-switch__track" aria-hidden="true" />
        <span>Show everything, including no access</span>
      </label>
    </div>
  );
}
