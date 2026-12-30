export type GuardrailMode = "enforce" | "monitor" | "off";
export type GuardrailCheck = { key: string; label: string; description: string };

/** The organization-wide guardrails, as the studio shows them. Every agent run goes through them; none is set per agent. */
export type AgentGuardrails = {
  mode: GuardrailMode;
  inputChecks: GuardrailCheck[];
  outputPii: "redact" | "allow";
  outputRedacts: string[];
  dailyTokenBudget: number | null;
  tenantDailyTokenQuota: number | null;
  tenantRequestsPerMinute: number | null;
};

const DEFAULT_CHECKS: GuardrailCheck[] = [
  { key: "prompt_injection", label: "Prompt injection", description: "Questions that try to override the agent's instructions are refused before the model is asked." },
  { key: "unsafe_content", label: "Unsafe content", description: "Requests for violence, self-harm, illegal activity or hate speech are refused before the model is asked." }
];
const DEFAULT_REDACTS = ["E-mail addresses", "Phone numbers", "Card numbers", "Social security numbers", "API keys and secrets"];

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === "object" && value !== null && !Array.isArray(value);
const numberOrNull = (value: unknown) => (typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : null);
const humanize = (value: string) => value.replace(/[_-]+/g, " ").trim().replace(/^./, (first) => first.toUpperCase());
/** A key such as "api_key" becomes "Api key"; text that already reads as a label ("E-mail addresses") is left alone. */
const labelFrom = (value: string) => (/\s/.test(value) || /^[A-Z]/.test(value) ? value : humanize(value));

function checksOf(value: unknown): GuardrailCheck[] {
  if (!Array.isArray(value)) return DEFAULT_CHECKS;
  return value.flatMap((item, index): GuardrailCheck[] => {
    if (typeof item === "string" && item) return [{ key: `check-${index}`, label: labelFrom(item), description: "" }];
    if (!isRecord(item)) return [];
    const key = typeof item.key === "string" && item.key ? item.key : `check-${index}`;
    const label = typeof item.label === "string" && item.label ? item.label : humanize(key);
    return [{ key, label, description: typeof item.description === "string" ? item.description : "" }];
  });
}

function redactsOf(source: Record<string, unknown>): string[] {
  const value = source.output_redacts ?? source.output_redactions ?? source.redacts;
  if (!Array.isArray(value)) return DEFAULT_REDACTS;
  return value.flatMap((item) => (typeof item === "string" && item ? [labelFrom(item)] : []));
}

/** What `GET /agents/guardrails` said, made safe to show: null when it is not a policy at all (so the screen says it is
 *  unavailable instead of guessing), and a sensible wording where a field is missing from an older server. */
export function parseGuardrails(raw: unknown): AgentGuardrails | null {
  if (!isRecord(raw)) return null;
  const mode = raw.mode;
  if (mode !== "enforce" && mode !== "monitor" && mode !== "off") return null;
  return {
    mode,
    inputChecks: checksOf(raw.input_checks),
    outputPii: raw.output_pii === "allow" ? "allow" : "redact",
    outputRedacts: redactsOf(raw),
    dailyTokenBudget: numberOrNull(raw.daily_token_budget),
    tenantDailyTokenQuota: numberOrNull(raw.tenant_daily_token_quota),
    tenantRequestsPerMinute: numberOrNull(raw.tenant_requests_per_minute)
  };
}

export const MODE_LABEL: Record<GuardrailMode, string> = { enforce: "Enforced", monitor: "Monitoring only", off: "Off" };
export const MODE_NOTE: Record<GuardrailMode, string> = {
  enforce: "A question that trips a check is refused, and what the model writes is cleaned before anyone sees it.",
  monitor: "Nothing is refused or changed. What would have been is counted and logged, so the rules can be tuned.",
  off: "Questions and answers are not checked."
};

/** "No limit" for 0, "Not reported" when the server did not say, otherwise the number with its unit. */
export function limitLabel(value: number | null, unit: string): string {
  if (value === null) return "Not reported";
  if (value === 0) return "No limit";
  return `${value.toLocaleString("en-US")} ${unit}`;
}
