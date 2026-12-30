"use client";

import { LoaderCircle, Save } from "lucide-react";
import { useId, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { normalizePromptDraft, validatePromptDraft, variablesIn, type PromptErrors, type PromptField } from "@/lib/prompt-draft";
import type { PromptDraft, PromptOptions } from "@/lib/types";

export type PromptFormMode = "create" | "version" | "override";

type Props = {
  mode: PromptFormMode;
  /** The template's name when it already has one (a new version, or an organization's copy of a platform template). */
  name?: string;
  initial: PromptDraft;
  limits?: PromptOptions["limits"];
  busy: boolean;
  onSubmit: (name: string, draft: PromptDraft) => Promise<boolean>;
  onCancel: () => void;
};

const COPY: Record<PromptFormMode, { submit: string; note: string }> = {
  create: { submit: "Create template", note: "A new template goes live as version 1." },
  version: { submit: "Add version", note: "It is saved as a new version on staging and nothing uses it until you promote it." },
  override: { submit: "Save", note: "Your organization gets its own template of this name, which replaces the platform's for you alone. It goes live as version 1." }
};

/** Writing a template: Jinja text with {{ variables }} that the prompt lab fills in. */
export function PromptForm({ mode, name: fixedName, initial, limits, busy, onSubmit, onCancel }: Props) {
  const id = useId();
  const [name, setName] = useState(fixedName ?? "");
  const [draft, setDraft] = useState<PromptDraft>(initial);
  const [errors, setErrors] = useState<PromptErrors>({});
  const refs = useRef<Partial<Record<PromptField, HTMLElement | null>>>({});
  const variables = variablesIn(draft.template);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    const found = validatePromptDraft(mode === "version" ? null : name, draft, limits);
    setErrors(found);
    const first = (["name", "description", "template"] as PromptField[]).find((field) => found[field]);
    if (first) {
      refs.current[first]?.focus();
      return;
    }
    await onSubmit(fixedName ?? name, normalizePromptDraft(draft));
  }

  const error = (field: PromptField) => errors[field] && <small id={`${id}-${field}-error`} className="field-error" role="alert">{errors[field]}</small>;
  const invalid = (field: PromptField) => ({ "aria-invalid": errors[field] ? true : undefined, "aria-describedby": errors[field] ? `${id}-${field}-error` : undefined });

  return (
    <form className="agent-form" onSubmit={(event) => void submit(event)} noValidate aria-label={mode === "version" ? `New version of ${fixedName}` : "Template details"}>
      {mode !== "version" && (
        <div className="field">
          <label htmlFor={`${id}-name`}>Name</label>
          <input id={`${id}-name`} ref={(node) => { refs.current.name = node; }} value={name} readOnly={mode === "override"} maxLength={63} placeholder="for example, release_notes" autoComplete="off" onChange={(event) => setName(event.target.value)} {...invalid("name")} />
          <small className="muted">{mode === "override" ? "The name stays the same, so the organization's copy replaces the platform's." : "Lowercase letters, digits, hyphens and underscores. It cannot be changed later."}</small>
          {error("name")}
        </div>
      )}

      <div className="field">
        <label htmlFor={`${id}-description`}>Description</label>
        <input id={`${id}-description`} ref={(node) => { refs.current.description = node; }} value={draft.description} maxLength={limits?.description_chars ?? 200} placeholder="What this template is for (optional)" onChange={(event) => setDraft({ ...draft, description: event.target.value })} {...invalid("description")} />
        {error("description")}
      </div>

      <div className="field">
        <label htmlFor={`${id}-template`}>Template</label>
        <textarea id={`${id}-template`} className="prompt-text-input" ref={(node) => { refs.current.template = node; }} rows={14} spellCheck={false} value={draft.template} maxLength={limits?.template_chars} onChange={(event) => setDraft({ ...draft, template: event.target.value })} {...invalid("template")} />
        <small className="muted">
          {variables.length ? <>Variables: {variables.map((variable) => <code key={variable} className="prompt-var">{variable}</code>)}</> : "Write {{ name }} where a value goes; there are no variables yet."}
          {limits && <> · {draft.template.length} of {limits.template_chars} characters</>}
        </small>
        {error("template")}
      </div>

      <div className="agent-form__footer">
        <span className="muted">{COPY[mode].note}</span>
        <span className="agent-form__actions">
          <Button type="button" variant="ghost" onClick={onCancel} disabled={busy}>Cancel</Button>
          <Button type="submit" disabled={busy} icon={busy ? <LoaderCircle className="spin" size={16} /> : <Save size={16} />}>{COPY[mode].submit}</Button>
        </span>
      </div>
    </form>
  );
}
