import type { PromptDraft, PromptOptions } from "@/lib/types";

/** The template form's rules. They repeat what the API enforces (prompts/admin.py) only so that a mistake is pointed out
 *  beside the field; the API still decides, and its message is shown if it refuses (it alone can check the Jinja). */

export const NAME_PATTERN = /^[a-z][a-z0-9_-]{1,62}$/;
export const RESERVED_NAMES = ["options"];
export const RESERVED_PREFIX = "agent_";
const DEFAULT_LIMITS: PromptOptions["limits"] = { template_chars: 20000, description_chars: 200, templates_per_organization: 100 };

export type PromptField = "name" | "template" | "description";
export type PromptErrors = Partial<Record<PromptField, string>>;

export const emptyPromptDraft = (): PromptDraft => ({ template: "", description: "" });

/** The variables a template names, as the server counts them ({{ name }} on its own), in alphabetical order. */
export function variablesIn(template: string): string[] {
  const found = new Set<string>();
  for (const match of template.matchAll(/\{\{?\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}?\}/g)) found.add(match[1]);
  return [...found].sort();
}

export function normalizePromptDraft(draft: PromptDraft): PromptDraft {
  return { template: draft.template.trim(), description: draft.description.trim() };
}

export function validatePromptDraft(name: string | null, draft: PromptDraft, limits: PromptOptions["limits"] = DEFAULT_LIMITS): PromptErrors {
  const errors: PromptErrors = {};
  if (name !== null) {
    if (!NAME_PATTERN.test(name)) errors.name = "Use 2 to 63 characters: lowercase letters, digits, hyphens and underscores, starting with a letter.";
    else if (RESERVED_NAMES.includes(name) || name.startsWith(RESERVED_PREFIX)) errors.name = `"${name}" is reserved; the platform uses names like it. Choose another.`;
  }
  const template = draft.template.trim();
  if (!template) errors.template = "Write the template text.";
  else if (template.length > limits.template_chars) errors.template = `Keep the template under ${limits.template_chars} characters.`;
  if (draft.description.trim().length > limits.description_chars) errors.description = `Keep the description under ${limits.description_chars} characters.`;
  return errors;
}
