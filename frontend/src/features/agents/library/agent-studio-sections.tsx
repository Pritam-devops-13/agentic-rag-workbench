"use client";

import { Bot, Calculator, CalendarClock, Check, Search, Wrench } from "lucide-react";
import type { MutableRefObject, ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { useModelLabels } from "@/hooks/use-model-labels";
import { APPROVAL_MODES, DESCRIPTION_RANGE, GENERATION_LIMITS, HANDOFF_MODES, hasGenerationSettings, type DraftErrors, type DraftField } from "@/lib/agent-draft";
import type { AgentDraft, AgentOptions, HandoffMode, RegistryAgentDetail } from "@/lib/types";

export type StudioTab = "overview" | "instructions" | "tools" | "advanced" | "guardrails";
export type StudioField = DraftField | "workspace";

/** Which tab holds each field, so a problem can be shown where it is. */
export const FIELD_TAB: Record<StudioField, StudioTab> = {
  name: "overview",
  workspace: "overview",
  description: "overview",
  instructions: "instructions",
  handoffs: "tools",
  max_steps: "advanced",
  max_tokens: "advanced",
  top_p: "advanced",
  temperature: "advanced"
};

export type SectionProps = {
  /** A prefix that keeps the field ids of this page apart from any other form on it. */
  id: string;
  draft: AgentDraft;
  set: <K extends keyof AgentDraft>(key: K, value: AgentDraft[K]) => void;
  /** The problems to show beside fields: only those the person has reached. */
  errors: DraftErrors;
  refs: MutableRefObject<Partial<Record<StudioField, HTMLElement | null>>>;
  /** Nothing here can be changed: a platform agent, or someone who may only read. */
  readOnly: boolean;
};

/** An empty box is null (the platform default); text that is not a number is NaN, which validation refuses. */
function readNumber(input: HTMLInputElement): number | null {
  if (input.value === "") return input.validity.badInput ? Number.NaN : null;
  return input.valueAsNumber;
}

const numberValue = (value: number | null) => (value === null || Number.isNaN(value) ? "" : value);

function useFieldHelpers({ id, errors, refs }: Pick<SectionProps, "id" | "errors" | "refs">) {
  const error = (field: DraftField) => errors[field] && <small id={`${id}-${field}-error`} className="field-error" role="alert">{errors[field]}</small>;
  const invalid = (field: DraftField) => ({ "aria-invalid": errors[field] ? true : undefined, "aria-describedby": errors[field] ? `${id}-${field}-error` : undefined });
  const ref = (field: StudioField) => (node: HTMLElement | null) => { refs.current[field] = node; };
  return { error, invalid, ref };
}

export type WorkspaceChoice = {
  /** A new agent is placed in a workspace, chosen here (or fixed by a request). Otherwise the one it is in is only shown. */
  choosable: boolean;
  options: Array<{ id: string; name: string }>;
  loading: boolean;
  value: string;
  onChange: (id: string) => void;
  locked: { id: string; name: string } | null;
  /** Shown when the agent already has a workspace (or none: "Built-in"). */
  label: string;
  error: boolean;
};

type IdentityProps = SectionProps & {
  nameEditable: boolean;
  name: string;
  onName: (name: string) => void;
  nameError?: string;
  nameHelp: string;
  workspace: WorkspaceChoice;
};

/** Who this agent is: its name, the workspace it belongs to, and what it is for. */
export function IdentitySection(props: IdentityProps) {
  const { id, draft, set, readOnly, nameEditable, name, onName, nameError, nameHelp, workspace } = props;
  const { error, invalid, ref } = useFieldHelpers(props);
  return (
    <div className="agent-section">
      <div className="agent-form__row">
      <div className="field">
        <label htmlFor={`${id}-name`}>Name</label>
        <input id={`${id}-name`} ref={ref("name") as (node: HTMLInputElement | null) => void} value={name} readOnly={!nameEditable} maxLength={63} placeholder="for example, billing-help" autoComplete="off" onChange={(event) => onName(event.target.value)} aria-invalid={nameError ? true : undefined} aria-describedby={nameError ? `${id}-name-error` : undefined} />
        <small className="muted">{nameHelp}</small>
        {nameError && <small id={`${id}-name-error`} className="field-error" role="alert">{nameError}</small>}
      </div>

      <div className="field">
        <label htmlFor={`${id}-workspace`}>Workspace</label>
        {workspace.choosable && !workspace.locked ? (
          <select id={`${id}-workspace`} ref={ref("workspace") as (node: HTMLSelectElement | null) => void} value={workspace.value} required aria-required="true" aria-invalid={workspace.error ? true : undefined} aria-describedby={`${id}-workspace-help${workspace.error ? ` ${id}-workspace-error` : ""}`} onChange={(event) => workspace.onChange(event.target.value)}>
            <option value="">{workspace.loading ? "Loading workspaces…" : "Choose a workspace"}</option>
            {workspace.options.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
        ) : (
          <input id={`${id}-workspace`} value={workspace.locked?.name ?? workspace.label} readOnly aria-describedby={`${id}-workspace-help`} />
        )}
        <small id={`${id}-workspace-help`} className={workspace.choosable && !workspace.locked && !workspace.loading && workspace.options.length === 0 ? "field-warning" : "muted"}>
          {workspace.locked ? "Set by the request: only the people who may run this workspace's agents can use it." : workspace.choosable ? (!workspace.loading && workspace.options.length === 0 ? "There is no workspace to place the agent in yet. Create one first." : "An agent belongs to a workspace, and only the people who may run its agents can use it.") : "Where the agent lives cannot be changed."}
        </small>
        {workspace.error && <small id={`${id}-workspace-error`} className="field-error" role="alert">Choose a workspace for the agent.</small>}
      </div>
      </div>

      <div className="field">
        <label htmlFor={`${id}-description`}>Description</label>
        <input id={`${id}-description`} ref={ref("description") as (node: HTMLInputElement | null) => void} value={draft.description} readOnly={readOnly} maxLength={DESCRIPTION_RANGE.max} placeholder="What this agent is for" onChange={(event) => set("description", event.target.value)} {...invalid("description")} />
        <small className="muted">The supervisor reads this to choose between agents, so say what questions it handles.</small>
        {error("description")}
      </div>
    </div>
  );
}

/** The instructions the agent follows. */
export function InstructionsSection(props: SectionProps & { limits?: AgentOptions["limits"] }) {
  const { id, draft, set, readOnly, limits } = props;
  const { error, invalid, ref } = useFieldHelpers(props);
  return (
    <div className="agent-section">
      <div className="field">
        <label htmlFor={`${id}-instructions`}>Instructions</label>
        <textarea id={`${id}-instructions`} ref={ref("instructions") as (node: HTMLTextAreaElement | null) => void} rows={16} value={draft.instructions} readOnly={readOnly} maxLength={limits?.instructions_chars} onChange={(event) => set("instructions", event.target.value)} {...invalid("instructions")} />
        {limits && <small className="muted">{draft.instructions.length} of {limits.instructions_chars} characters</small>}
        {error("instructions")}
      </div>
    </div>
  );
}

type ToolsProps = SectionProps & {
  options: AgentOptions | null;
  /** Every agent in the library: the choices for who this one may hand off to. */
  agentNames: string[];
  self: string;
};

const TOOL_ICONS: Record<string, typeof Wrench> = { calculator: Calculator, date: CalendarClock, lookup: Search };

/** The tool that searches the web. It is not a card like the others: it costs money for every use, so it has a switch of its own. */
export const WEB_SEARCH_TOOL = "web_search";

/** One choice as a selectable tile: a real checkbox or radio (so keyboard and screen readers work as always), drawn as a card
 *  with a check mark when chosen. */
function Tile({ type, name, checked, onChange, icon, title, description, extra }: {
  type: "checkbox" | "radio";
  name?: string;
  checked: boolean;
  onChange: () => void;
  icon?: ReactNode;
  title: string;
  description?: string;
  extra?: ReactNode;
}) {
  return (
    <label className={`tile${icon ? "" : " tile--plain"}`}>
      <input className="tile__input" type={type} name={name} checked={checked} onChange={onChange} />
      {icon && <span className="tile__icon" aria-hidden="true">{icon}</span>}
      <span className="tile__text"><strong>{title}</strong>{description && <small className="muted">{description}</small>}{extra}</span>
      <span className="tile__check" aria-hidden="true"><Check size={14} /></span>
    </label>
  );
}

/** What the agent may use, and who it may hand a question to. */
export function ToolsSection(props: ToolsProps) {
  const { id, draft, set, readOnly, options, agentNames, self } = props;
  const { error, invalid, ref } = useFieldHelpers(props);
  const searchOn = draft.tools.includes(WEB_SEARCH_TOOL);
  // The server lists web search among the tools only while some model is set up to search.
  const searchSetUp = options?.tools.some((tool) => tool.name === WEB_SEARCH_TOOL) ?? false;
  const toggle = (list: string[], item: string) => (list.includes(item) ? list.filter((existing) => existing !== item) : [...list, item]);
  // Who it may hand off to: everyone else in the library, plus any name already on the agent that is no longer there
  // (shown so it can be removed rather than silently kept).
  const candidates = [...new Set([...agentNames.filter((other) => other !== self), ...draft.handoffs])].sort();
  const changeMode = (next: HandoffMode) => {
    set("handoff_mode", next);
    if (next === "fixed" && draft.handoffs.length > 1) set("handoffs", draft.handoffs.slice(0, 1));
  };
  return (
    <div className="agent-section">
      <fieldset className="field choice-list studio-group" disabled={readOnly}>
        <legend>Tools it may use</legend>
        <p className="studio-section__hint">Pick what it may call to answer. It uses a tool only when a question needs one.</p>
        {options ? (
          <div className="tile-grid">
            {options.tools.filter((tool) => tool.name !== WEB_SEARCH_TOOL).map((tool) => {
              const Icon = TOOL_ICONS[tool.name] ?? Wrench;
              return <Tile key={tool.name} type="checkbox" checked={draft.tools.includes(tool.name)} onChange={() => set("tools", toggle(draft.tools, tool.name))} icon={<Icon size={20} />} title={tool.name} description={tool.description} />;
            })}
          </div>
        ) : <p className="muted">The list of tools could not be loaded, so none can be chosen now.</p>}
        {options && !draft.tools.length && <small className="muted">With no tools it answers from what it knows.</small>}
      </fieldset>

      <fieldset className="field choice-list studio-group" disabled={readOnly}>
        <legend>Web search</legend>
        <p className="studio-section__hint">Lets it look things up on the web when a question needs current information. The model&apos;s provider bills each search, and the pages it used are listed under the answer.</p>
        <label className="ao-switch">
          <input type="checkbox" role="switch" checked={searchOn} disabled={!searchSetUp && !searchOn} onChange={() => set("tools", toggle(draft.tools, WEB_SEARCH_TOOL))} />
          <span className="ao-switch__track" aria-hidden="true" />
          <span>Web search: {searchOn ? "On" : "Off"}</span>
        </label>
        {!searchSetUp && <small className="muted">{searchOn ? "It is on, but no model is set up for web search now (or it has been switched off), so this agent cannot search until one is." : options ? "No model is set up for web search, or it has been switched off, so it cannot be turned on. An administrator turns it on for a model in the deployment's settings." : "The list of tools could not be loaded, so this cannot be changed now."}</small>}
      </fieldset>

      <fieldset className="field choice-list studio-group" disabled={readOnly}>
        <legend>Tool approval</legend>
        <p className="studio-section__hint">When a tool call pauses for human approval before executing.</p>
        <div className="tile-grid tile-grid--modes">
          {APPROVAL_MODES.map((option) => <Tile key={option.value} type="radio" name={`${id}-approval`} checked={(draft.approval_mode ?? "risk") === option.value} onChange={() => set("approval_mode", option.value)} title={option.label} description={option.help} />)}
        </div>
      </fieldset>

      <fieldset className="field choice-list studio-group" disabled={readOnly}>
        <legend>Handing off</legend>
        <p className="studio-section__hint">Whether it can pass a question on to another agent in the library.</p>
        <div className="tile-grid tile-grid--modes">
          {HANDOFF_MODES.map((option) => <Tile key={option.value} type="radio" name={`${id}-mode`} checked={draft.handoff_mode === option.value} onChange={() => changeMode(option.value)} title={option.label} description={option.help} />)}
        </div>
      </fieldset>

      {draft.handoff_mode !== "none" && (
        <fieldset className="field choice-list studio-group" disabled={readOnly} ref={ref("handoffs") as (node: HTMLFieldSetElement | null) => void} tabIndex={-1} {...invalid("handoffs")}>
          <legend>{draft.handoff_mode === "fixed" ? "Hands off to" : "May hand off to"}</legend>
          {candidates.length ? (
            <div className="tile-grid">
              {candidates.map((other) => (
                <Tile
                  key={other}
                  type={draft.handoff_mode === "fixed" ? "radio" : "checkbox"}
                  name={`${id}-target`}
                  checked={draft.handoffs.includes(other)}
                  onChange={() => set("handoffs", draft.handoff_mode === "fixed" ? [other] : toggle(draft.handoffs, other))}
                  icon={<Bot size={20} />}
                  title={other}
                  extra={!agentNames.includes(other) ? <small className="muted">Not in the library now; it is skipped until it exists.</small> : undefined}
                />
              ))}
            </div>
          ) : <p className="muted">There is no other agent to hand off to yet. Create one first, then come back.</p>}
          {error("handoffs")}
        </fieldset>
      )}
    </div>
  );
}

/** The model and how it is asked, in three cards: the model, the limits on one run, and the generation settings. */
export function AdvancedSection(props: SectionProps & { options: AgentOptions | null; onResetGeneration: () => void }) {
  const { id, draft, set, readOnly, options, onResetGeneration } = props;
  const { error, invalid, ref } = useFieldHelpers(props);
  const limits = options?.limits;
  const labelOf = useModelLabels();
  return (
    <div className="agent-section studio-cards">
      <section className="studio-card" aria-label="Model options">
        <header><h3>Model</h3><p className="muted">Which model answers for this agent.</p></header>
        <div className="field">
          <label htmlFor={`${id}-model`}>Model</label>
          <select id={`${id}-model`} value={draft.model ?? ""} disabled={readOnly} onChange={(event) => set("model", event.target.value || null)}>
            <option value="">The model chosen for each request</option>
            {draft.model && !options?.models.includes(draft.model) && <option value={draft.model}>{labelOf(draft.model)} (not available now)</option>}
            {options?.models.map((model) => <option key={model} value={model}>{labelOf(model)}</option>)}
          </select>
          <small className="muted">Leave it on the default to let the platform pick a model for each question.</small>
        </div>
      </section>

      <section className="studio-card" aria-label="Limit options">
        <header><h3>Limits</h3><p className="muted">How much work one question may use.</p></header>
        <div className="field">
          <label htmlFor={`${id}-steps`}>Max steps</label>
          <input id={`${id}-steps`} ref={ref("max_steps") as (node: HTMLInputElement | null) => void} type="number" min={1} max={limits?.max_steps ?? 10} value={Number.isNaN(draft.max_steps) ? "" : draft.max_steps} readOnly={readOnly} onChange={(event) => set("max_steps", event.target.valueAsNumber)} {...invalid("max_steps")} />
          <small className="muted">How many model calls it may spend on one question.</small>
          {error("max_steps")}
        </div>
        <div className="field">
          <label htmlFor={`${id}-max-tokens`}>Max tokens</label>
          <input id={`${id}-max-tokens`} ref={ref("max_tokens") as (node: HTMLInputElement | null) => void} type="number" inputMode="numeric" min={GENERATION_LIMITS.max_tokens.min} max={GENERATION_LIMITS.max_tokens.max} step={1} value={numberValue(draft.max_tokens)} readOnly={readOnly} placeholder="Default" onChange={(event) => set("max_tokens", readNumber(event.target))} {...invalid("max_tokens")} />
          <small className="muted">Longest answer the model may write. Empty = platform default.</small>
          {error("max_tokens")}
        </div>
      </section>

      <fieldset className="studio-card agent-form__generation">
        <legend className="studio-card__legend">Generation settings</legend>
        <p className="muted">How freely the model words its answers.</p>
        <div className="field">
          <label htmlFor={`${id}-top-p`}>Top P</label>
          <input id={`${id}-top-p`} ref={ref("top_p") as (node: HTMLInputElement | null) => void} type="number" inputMode="decimal" min={0} max={GENERATION_LIMITS.top_p.max} step={0.05} value={numberValue(draft.top_p)} readOnly={readOnly} placeholder="Default" onChange={(event) => set("top_p", readNumber(event.target))} {...invalid("top_p")} />
          <small className="muted">Share of likely words the model considers; lower is more focused. Empty = default.</small>
          {error("top_p")}
        </div>
        <div className="field">
          <label htmlFor={`${id}-temperature`}>Temperature</label>
          <input id={`${id}-temperature`} ref={ref("temperature") as (node: HTMLInputElement | null) => void} type="number" inputMode="decimal" min={0} max={GENERATION_LIMITS.temperature.max} step={0.1} value={numberValue(draft.temperature)} readOnly={readOnly} placeholder="Default" onChange={(event) => set("temperature", readNumber(event.target))} {...invalid("temperature")} />
          <small className="muted">Randomness; 0 is most predictable. Empty = default.</small>
          {error("temperature")}
        </div>
        {!readOnly && <div><Button type="button" variant="ghost" disabled={!hasGenerationSettings(draft)} onClick={onResetGeneration}>Reset to defaults</Button><small className="muted"> Clears max tokens, top P and temperature.</small></div>}
      </fieldset>
    </div>
  );
}

/** The saved version in one line, for the Overview tab: "Model: chosen per request · 3 tools · answers on its own · up to 4 steps ·
 *  default generation settings". */
export function configLine(detail: RegistryAgentDetail, labelOf: (name: string) => string = (name) => name): string {
  const mode = HANDOFF_MODES.find((item) => item.value === detail.handoff_mode);
  const handoff = (mode?.label ?? detail.handoff_mode).toLowerCase() + (detail.handoffs.length > 0 ? `: ${detail.handoffs.join(", ")}` : "");
  const generation = [
    detail.max_tokens != null ? `max tokens ${detail.max_tokens}` : null,
    detail.top_p != null ? `top P ${detail.top_p}` : null,
    detail.temperature != null ? `temperature ${detail.temperature}` : null
  ].filter((item): item is string => item !== null);
  return [
    `Model: ${detail.model ? labelOf(detail.model) : "chosen per request"}`,
    `${detail.tools.length} ${detail.tools.length === 1 ? "tool" : "tools"}`,
    handoff,
    `up to ${detail.max_steps} ${detail.max_steps === 1 ? "step" : "steps"}`,
    generation.length ? generation.join(", ") : "default generation settings"
  ].join(" · ");
}

/** How an agent is set up, as the saved version has it (read-only): the playground's
 *  Configuration tab. A setting that is not set says "default". */
export function AgentConfigList({ detail }: { detail: RegistryAgentDetail }) {
  const labelOf = useModelLabels();
  const mode = HANDOFF_MODES.find((item) => item.value === detail.handoff_mode);
  return (
    <dl className="agent-config">
      <div><dt>Model</dt><dd>{detail.model ? labelOf(detail.model) : "The model chosen for each request"}</dd></div>
      <div><dt>Tools</dt><dd>{detail.tools.length ? detail.tools.join(", ") : "None"}</dd></div>
      <div><dt>Handing off</dt><dd>{mode?.label ?? detail.handoff_mode}{detail.handoffs.length > 0 && <>: {detail.handoffs.join(", ")}</>}</dd></div>
      <div><dt>Max steps</dt><dd>{detail.max_steps}</dd></div>
      <div><dt>Max tokens</dt><dd>{detail.max_tokens ?? "default"}</dd></div>
      <div><dt>Top P</dt><dd>{detail.top_p ?? "default"}</dd></div>
      <div><dt>Temperature</dt><dd>{detail.temperature ?? "default"}</dd></div>
    </dl>
  );
}
