/** How a person asks the model to answer: three presets in plain words, or Custom. The words on screen are "Creativity",
 *  "Variety of wording" and "Reply length", never temperature, top p or max tokens. The presets' actual numbers live on the server
 *  (core/reply_style.py); this only names them and carries a Custom choice. */

export type StyleName = "precise" | "balanced" | "creative" | "custom";

/** Custom's three sliders. They always have a value: they start where a sensible answer is, and are all sent. */
export type CustomSettings = { temperature: number; top_p: number; max_tokens: number };
export type ReplyStyleChoice = { style: StyleName; custom: CustomSettings };

export const PRESETS: Array<{ name: StyleName; label: string; hint: string }> = [
  { name: "precise", label: "Precise", hint: "Short, focused and consistent. Best for facts, code and summaries." },
  { name: "balanced", label: "Balanced", hint: "Clear and natural. A good everyday choice." },
  { name: "creative", label: "Creative", hint: "More varied and exploratory. Best for ideas, names and drafts." },
  { name: "custom", label: "Custom", hint: "Set creativity, variety and length yourself." }
];

/** The ranges the server accepts for Custom (it refuses anything outside them). */
export const LIMITS = {
  temperature: { min: 0, max: 2, step: 0.05, start: 0.8 },
  top_p: { min: 0.05, max: 1, step: 0.05, start: 0.9 },
  max_tokens: { min: 16, max: 4096, step: 16, start: 1024 }
} as const;

type Range = { min: number; max: number; step: number };

export const DEFAULT_CUSTOM: CustomSettings = { temperature: LIMITS.temperature.start, top_p: LIMITS.top_p.start, max_tokens: LIMITS.max_tokens.start };
export const DEFAULT_CHOICE: ReplyStyleChoice = { style: "balanced", custom: DEFAULT_CUSTOM };

/** The nearest value a slider can actually show. A range input whose value is off its step makes the browser call the whole form
 *  invalid, and a form that is invalid does not send: so every value is put on a step before it reaches a slider. */
export function snapToStep(value: number, range: Range): number {
  const steps = Math.round((Math.min(range.max, Math.max(range.min, value)) - range.min) / range.step);
  return Math.round((range.min + steps * range.step) * 1e6) / 1e6;
}

/** In agent chat there is one more choice, and it is the default: leave the agent exactly as its author made it. */
export type AgentStyleName = StyleName | "own";
export type AgentStyleChoice = { style: AgentStyleName; custom: CustomSettings };
export const AGENT_OWN = { name: "own" as const, label: "Agent's own", hint: "Exactly as its author set it up: the settings it was tested with." };
export const DEFAULT_AGENT_CHOICE: AgentStyleChoice = { style: "own", custom: DEFAULT_CUSTOM };

/** On the Documents screen the extra card is "Standard", and it is the default: the answer as documents have always been
 *  written (steady and repeatable, no length limit). It is the same idea as the agent's own, so it shares its choice and parsing. */
export const DOCUMENT_STANDARD = { name: "own" as const, label: "Standard", hint: "Steady, repeatable answers with no length limit: how documents have always answered." };
export const DEFAULT_DOCUMENT_CHOICE: AgentStyleChoice = DEFAULT_AGENT_CHOICE;

/** The fields to add to a document question. Nothing for "Standard". A preset is its name; Custom carries all three values
 *  (a question to documents is one plain model call, so variety of wording applies, unlike an agent's JSON steps). */
export function documentRequestFields(choice: AgentStyleChoice): { style?: StyleName; custom?: CustomSettings } {
  return choice.style === "own" ? {} : requestFields({ style: choice.style, custom: choice.custom });
}

export const styleLabel = (style: AgentStyleName): string => (style === "own" ? AGENT_OWN.label : PRESETS.find((item) => item.name === style)?.label ?? "Balanced");

/** A reply length in words, which people know, from tokens, which they do not (about three quarters of a word each). */
export const approxWords = (tokens: number): number => Math.max(10, Math.round((tokens * 0.75) / 10) * 10);

/** The fields to add to a chat request. A preset is just its name (the server knows its numbers); Custom carries the three values. */
export function requestFields(choice: ReplyStyleChoice): { style: StyleName; custom?: CustomSettings } {
  return choice.style === "custom" ? { style: "custom", custom: choice.custom } : { style: choice.style };
}

/** The fields to add to an agent run. Nothing for "Agent's own". A preset is its name. Custom carries creativity and a length (an agent
 *  has no variety-of-wording setting, and a length is asked for in words: its steps are JSON, which a token cap would cut off). */
export function agentRequestFields(choice: AgentStyleChoice): { style?: StyleName; custom?: { temperature: number; max_tokens: number } } {
  if (choice.style === "own") return {};
  if (choice.style !== "custom") return { style: choice.style };
  return { style: "custom", custom: { temperature: choice.custom.temperature, max_tokens: choice.custom.max_tokens } };
}

const valueOr = (value: unknown, range: Range & { start: number }): number => (typeof value === "number" && Number.isFinite(value) && value >= range.min && value <= range.max ? snapToStep(value, range) : range.start);

/** A remembered agent choice, checked: anything that does not fit becomes "Agent's own". */
export function parseAgentChoice(raw: string | null): AgentStyleChoice {
  try {
    const found = raw ? (JSON.parse(raw) as { style?: unknown }) : null;
    if (found?.style === "own") return DEFAULT_AGENT_CHOICE;
  } catch { /* fall through to the ordinary parse */ }
  const parsed = parseChoice(raw);
  return raw && parsed !== DEFAULT_CHOICE ? parsed : DEFAULT_AGENT_CHOICE;
}

/** A remembered document choice, checked: anything that does not fit becomes "Standard". */
export const parseDocumentChoice = parseAgentChoice;

/** A remembered choice, checked: anything that does not fit (an old format, a hand-edited value) becomes the default. */
export function parseChoice(raw: string | null): ReplyStyleChoice {
  if (!raw) return DEFAULT_CHOICE;
  try {
    const found = JSON.parse(raw) as { style?: unknown; custom?: Record<string, unknown> };
    const style = PRESETS.some((item) => item.name === found.style) ? (found.style as StyleName) : null;
    if (!style) return DEFAULT_CHOICE;
    const custom: CustomSettings = {
      temperature: valueOr(found.custom?.temperature, LIMITS.temperature),
      top_p: valueOr(found.custom?.top_p, LIMITS.top_p),
      max_tokens: valueOr(found.custom?.max_tokens, LIMITS.max_tokens)
    };
    return { style, custom };
  } catch {
    return DEFAULT_CHOICE;
  }
}
