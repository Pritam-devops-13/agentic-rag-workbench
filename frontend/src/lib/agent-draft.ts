import type { AgentDraft, AgentOptions, ApprovalMode, HandoffMode, RegistryAgentDetail } from "@/lib/types";

/** The agent form's rules. They repeat what the API enforces (agents/spec.py and agents/admin.py) only so that a mistake
 *  is pointed out beside the field; the API still decides, and its message is shown if it refuses. */

export const NAME_PATTERN = /^[a-z][a-z0-9-]{1,62}$/;
export const RESERVED_NAMES = ["agent", "auto", "options"];
export const DESCRIPTION_RANGE = { min: 10, max: 500 };
const DEFAULT_LIMITS: AgentOptions["limits"] = { max_steps: 10, instructions_chars: 8000, agents_per_organization: 50 };

export type DraftField = "name" | "description" | "instructions" | "handoffs" | "max_steps" | "max_tokens" | "top_p" | "temperature";
/** The generation settings and the bounds the API enforces (agents/spec.py). Empty means the platform default. */
export const GENERATION_LIMITS = { max_tokens: { min: 1, max: 32768 }, top_p: { min: 0, max: 1 }, temperature: { min: 0, max: 2 } };

export type DraftErrors = Partial<Record<DraftField, string>>;

export const HANDOFF_MODES: Array<{ value: HandoffMode; label: string; help: string }> = [
  { value: "none", label: "Answers on its own", help: "It answers and the run ends." },
  { value: "model", label: "May hand off", help: "It decides whether another agent from the list below is better suited, and passes the question on." },
  { value: "fixed", label: "Always hands off", help: "Once it has answered, its answer goes to one named agent, which gives the final answer." }
];

export const APPROVAL_MODES: Array<{ value: ApprovalMode; label: string; help: string }> = [
  { value: "risk", label: "Risk-based (default)", help: "Low-risk local tools run automatically. External, medium-, or high-risk calls pause for human approval." },
  { value: "always", label: "Always ask", help: "Every tool call pauses for human approval before executing." },
  { value: "never", label: "Never ask", help: "Tool calls run without human approval pauses (live policy and guardrails still apply)." }
];

export function emptyDraft(): AgentDraft {
  return { description: "", instructions: "", model: null, tools: [], handoffs: [], handoff_mode: "none", max_steps: 4, max_tokens: null, top_p: null, temperature: null, approval_mode: "risk" };
}

/** The editable parts of an agent, as the starting point for its next version. */
export function draftFrom(detail: RegistryAgentDetail): AgentDraft {
  return {
    description: detail.description,
    instructions: detail.instructions,
    model: detail.model,
    tools: [...detail.tools],
    handoffs: [...detail.handoffs],
    handoff_mode: detail.handoff_mode,
    max_steps: detail.max_steps,
    max_tokens: detail.max_tokens ?? null,
    top_p: detail.top_p ?? null,
    temperature: detail.temperature ?? null,
    approval_mode: detail.approval_mode ?? "risk"
  };
}

function cleanNumber(value: number | null): number | null {
  return value === null || Number.isNaN(value) ? null : value;
}

/** Whether any generation setting differs from the platform default. */
export function hasGenerationSettings(draft: Pick<AgentDraft, "max_tokens" | "top_p" | "temperature">): boolean {
  return draft.max_tokens !== null || draft.top_p !== null || draft.temperature !== null;
}

/** Whether two drafts would be sent as the same thing (the order of tools and hand-off targets does not matter). */
export function draftsEqual(a: AgentDraft, b: AgentDraft): boolean {
  const key = (draft: AgentDraft) => {
    const clean = normalizeDraft(draft);
    return JSON.stringify({ ...clean, tools: [...clean.tools].sort(), handoffs: [...clean.handoffs].sort() });
  };
  return key(a) === key(b);
}

/** What is sent: trimmed, and with no targets for an agent that does not hand off. */
export function normalizeDraft(draft: AgentDraft): AgentDraft {
  return {
    ...draft,
    description: draft.description.trim(),
    instructions: draft.instructions.trim(),
    handoffs: draft.handoff_mode === "none" ? [] : draft.handoffs,
    // An emptied box is null (the platform default), never NaN.
    max_tokens: cleanNumber(draft.max_tokens),
    top_p: cleanNumber(draft.top_p),
    temperature: cleanNumber(draft.temperature),
    approval_mode: draft.approval_mode ?? "risk"
  };
}

export function validateDraft(name: string | null, draft: AgentDraft, limits: AgentOptions["limits"] = DEFAULT_LIMITS): DraftErrors {
  const errors: DraftErrors = {};
  if (name !== null) {
    if (!NAME_PATTERN.test(name)) errors.name = "Use 2 to 63 characters: lowercase letters, digits and hyphens, starting with a letter.";
    else if (RESERVED_NAMES.includes(name)) errors.name = `"${name}" is reserved. Choose another name.`;
  }
  const description = draft.description.trim();
  if (description.length < DESCRIPTION_RANGE.min || description.length > DESCRIPTION_RANGE.max) {
    errors.description = `Describe what it is for in ${DESCRIPTION_RANGE.min} to ${DESCRIPTION_RANGE.max} characters: the supervisor reads this to choose an agent.`;
  }
  const instructions = draft.instructions.trim();
  if (!instructions) errors.instructions = "Write the instructions the agent follows.";
  else if (instructions.length > limits.instructions_chars) errors.instructions = `Keep the instructions under ${limits.instructions_chars} characters.`;
  if (draft.handoff_mode === "model" && draft.handoffs.length < 1) errors.handoffs = "Choose at least one agent it may hand off to.";
  if (draft.handoff_mode === "fixed" && draft.handoffs.length !== 1) errors.handoffs = "Choose the one agent it always hands off to.";
  if (name !== null && draft.handoffs.includes(name)) errors.handoffs = "An agent cannot hand off to itself.";
  if (!Number.isInteger(draft.max_steps) || draft.max_steps < 1 || draft.max_steps > limits.max_steps) {
    errors.max_steps = `Choose a whole number of steps from 1 to ${limits.max_steps}.`;
  }
  const { max_tokens, top_p, temperature } = draft;
  if (max_tokens !== null && (!Number.isInteger(max_tokens) || max_tokens < 1 || max_tokens > GENERATION_LIMITS.max_tokens.max)) {
    errors.max_tokens = `Use a whole number from 1 to ${GENERATION_LIMITS.max_tokens.max.toLocaleString("en-US")}, or leave it empty.`;
  }
  if (top_p !== null && !(top_p > 0 && top_p <= 1)) errors.top_p = "Use a number above 0 and up to 1, or leave it empty.";
  if (temperature !== null && !(temperature >= 0 && temperature <= 2)) errors.temperature = "Use a number from 0 to 2, or leave it empty.";
  return errors;
}

/** A name the agent form accepts, made from free text such as the name written in a request: lowercase, words joined by
 *  hyphens, only letters, digits and hyphens, starting with a letter, at most 63 characters. Empty when nothing usable is
 *  left (the person writes one). The person can always change it. */
export function suggestAgentName(raw: string): string {
  const name = raw
    .trim()
    .toLowerCase()
    .replace(/[\s_]+/g, "-")
    .replace(/[^a-z0-9-]/g, "")
    .replace(/-{2,}/g, "-")
    .replace(/^[^a-z]+/, "")
    .slice(0, 63)
    .replace(/-+$/, "");
  return NAME_PATTERN.test(name) ? name : "";
}

/** An approved agent request the agents screen was opened for (`?request=req_...&name=...&purpose=...&project=...` to build, or
 *  `?request=req_...&delete=<agent>` to delete). */
export type AgentRequestContext = { requestId: string; name: string; purpose: string; projectId: string | null; deleteAgent: string | null };

const REQUEST_ID = /^[A-Za-z0-9_-]{1,64}$/;

/** What the address says about a request; null when it names none (or a malformed id, which is never sent to the server). */
export function parseAgentRequest(search: string): AgentRequestContext | null {
  const params = new URLSearchParams(search);
  const requestId = params.get("request")?.trim() ?? "";
  if (!REQUEST_ID.test(requestId)) return null;
  const project = params.get("project")?.trim() ?? "";
  const deleteAgent = params.get("delete")?.trim().slice(0, 80) ?? "";
  return { requestId, name: params.get("name") ?? "", purpose: params.get("purpose") ?? "", projectId: project || null, deleteAgent: deleteAgent || null };
}

/** The first draft for an agent built for a request: the purpose as the description (cut to what a description may be). */
export function draftForRequest(context: Pick<AgentRequestContext, "purpose">): AgentDraft {
  return { ...emptyDraft(), description: context.purpose.trim().slice(0, DESCRIPTION_RANGE.max) };
}
