"use client";

import { Eye, LoaderCircle } from "lucide-react";
import { useId, useState } from "react";

import { Button } from "@/components/ui/button";
import { apiRequest } from "@/lib/api";
import type { PromptPreview as Preview } from "@/lib/types";

type Props = { name: string; version: number; variables: string[] };

/** Fill a version in with some values and see the text it produces. No model is asked and nothing is saved. */
export function PromptPreview({ name, version, variables }: Props) {
  const id = useId();
  const [values, setValues] = useState<Record<string, string>>({});
  const [result, setResult] = useState<Preview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);

  async function run(event: React.FormEvent) {
    event.preventDefault();
    if (running) return;
    setRunning(true);
    setError(null);
    try {
      const filled = Object.fromEntries(variables.map((variable) => [variable, values[variable] ?? ""]));
      setResult(await apiRequest<Preview>(`/prompts/${encodeURIComponent(name)}/preview`, { method: "POST", body: JSON.stringify({ variables: filled, version }) }));
    } catch (caught) {
      setResult(null);
      setError(caught instanceof Error ? caught.message : "The template could not be previewed.");
    } finally {
      setRunning(false);
    }
  }

  return (
    <section className="try-panel" aria-label={`Preview ${name}`}>
      <h3>Preview</h3>
      <form className="workflow-form" onSubmit={(event) => void run(event)}>
        {variables.map((variable) => (
          <div className="field" key={variable}>
            <label htmlFor={`${id}-${variable}`}>{variable}</label>
            <textarea id={`${id}-${variable}`} rows={2} maxLength={8000} value={values[variable] ?? ""} onChange={(event) => setValues({ ...values, [variable]: event.target.value })} disabled={running} />
          </div>
        ))}
        {!variables.length && <p className="muted">This version has no variables, so it renders as it is written.</p>}
        <div className="workflow-form__footer">
          <span>Shows the text this version produces. No model is asked.</span>
          <Button type="submit" disabled={running} icon={running ? <LoaderCircle className="spin" size={16} /> : <Eye size={16} />}>{running ? "Rendering…" : "Preview"}</Button>
        </div>
      </form>
      {error && <p className="chat-error" role="alert">{error}</p>}
      {result && (
        <div className="agent-result">
          {result.missing.length > 0 && <p className="muted">Left empty, so they render as nothing: {result.missing.join(", ")}.</p>}
          <pre className="run-payload" aria-label="Rendered text">{result.rendered_prompt}</pre>
        </div>
      )}
    </section>
  );
}
