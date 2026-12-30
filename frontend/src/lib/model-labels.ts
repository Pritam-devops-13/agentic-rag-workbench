/** What to call a model on screen. A model is known to this app by the name of its gateway endpoint ("Luna_model"), which is not
 *  what anyone recognises: its provider's own id ("gpt-6-luna") is. Every screen that shows a model goes through here, so the
 *  rule is one rule: the provider's id when it is known, else the name (a model made by hand in MLflow has no id). */

export type ModelLabels = Record<string, string>;

export type NamedModel = { name: string; model_id?: string | null };

/** The labels in a list of models with their ids (the supervisor's screens carry the list rather than a map). */
export function labelsFrom(models: readonly NamedModel[] | undefined | null): ModelLabels {
  const labels: ModelLabels = {};
  for (const model of models ?? []) if (model.model_id) labels[model.name] = model.model_id;
  return labels;
}

/** A function that names a model, for a component that is handed the labels. */
export const labeller = (labels: ModelLabels | undefined | null) => (name: string): string => (labels && Object.hasOwn(labels, name) ? labels[name] : name);

/** A row from the usage reports: it carries its own id, worked out by the server from the current configuration. */
export const usageLabel = (row: { model: string; model_id?: string | null }): string => row.model_id || row.model;
