"use client";

import { Bot, Check, Scale, Settings2, SlidersHorizontal, Sparkles, Target, X, type LucideIcon } from "lucide-react";
import { useId } from "react";

import { Button } from "@/components/ui/button";
import { AGENT_OWN, approxWords, DEFAULT_CUSTOM, LIMITS, PRESETS, snapToStep, styleLabel, type AgentStyleChoice, type AgentStyleName, type CustomSettings, type ReplyStyleChoice, type StyleName } from "@/lib/reply-style";

type Choice = {
  /** The models a person may pick, and the one in use (null while the list is loading). */
  models: string[];
  model: string | null;
  /** What to call a model on screen (its provider's id when it has one). */
  labelOf?: (name: string) => string;
  onModel: (name: string) => void;
  value: ReplyStyleChoice;
  onChange: (next: ReplyStyleChoice) => void;
};

/** What each style looks like on its card: an icon and a short tag, so the choice reads at a glance. */
const LOOK: Record<AgentStyleName, { icon: LucideIcon; tag: string }> = {
  own: { icon: Bot, tag: "Unchanged" },
  precise: { icon: Target, tag: "Short · consistent" },
  balanced: { icon: Scale, tag: "Everyday" },
  creative: { icon: Sparkles, tag: "Varied · exploratory" },
  custom: { icon: Settings2, tag: "Your settings" }
};

/** The chat's header button for the settings panel: it shows the model and the reply style ("Haiku_model · Balanced") and opens or
 *  closes the panel. It is always there, even with a single model, so nobody has to hunt for it. */
export function SettingsToggle({ model, style, open, onToggle, controls }: { model: string | null; /** Already the label to show. */ style: StyleName; open: boolean; onToggle: () => void; controls: string }) {
  return (
    <button type="button" className="chat-chip" aria-expanded={open} aria-controls={controls} onClick={onToggle} title={open ? "Hide the settings" : "Choose the model and how it answers"}>
      <SlidersHorizontal size={15} aria-hidden="true" />
      <span>{model ?? "Model"}</span>
      <span className="chat-chip__style">{styleLabel(style)}</span>
    </button>
  );
}

/** The settings, in a panel at the left of the conversation: the model, three presets in plain words, and Custom. It sits beside
 *  the chat, so the conversation stays in view while it is open, and what is chosen applies to the next question at once. */
export function ChatSettingsPanel({ id, models, model, labelOf = (name) => name, onModel, value, onChange, onClose }: Choice & { id: string; onClose: () => void }) {
  const key = useId();
  return (
    <aside id={id} className="chat-side" role="group" aria-label="Chat settings" onKeyDown={(event) => { if (event.key === "Escape") onClose(); }}>
      <header className="chat-side__head">
        <strong>Chat settings</strong>
        <button type="button" className="icon-button" aria-label="Close settings" onClick={onClose}><X size={18} aria-hidden="true" /></button>
      </header>
      <section aria-labelledby={`${key}-model`}>
        <h3 id={`${key}-model`}>Model</h3>
        {models.length < 2
          ? <p className="chat-tray__single">{model ? labelOf(model) : "The default model"}</p>
          : <select className="chat-select" aria-labelledby={`${key}-model`} value={model ?? ""} onChange={(event) => onModel(event.target.value)}>{models.map((name) => <option key={name} value={name}>{labelOf(name)}</option>)}</select>}
      </section>

      <ReplyStylePicker value={value} onChange={onChange} />
    </aside>
  );
}

/** How should it answer? The cards (Precise, Balanced, Creative, Custom) and, for Custom, the sliders. Shared by plain chat, agent
 *  chat and the Documents screen. With ``agent`` there is one card more, "Agent's own", which changes nothing, and Custom has no
 *  "Variety of wording": an agent's steps are JSON, so only creativity (on the step that writes the answer) and a length in words
 *  apply to it. ``own`` adds a card of that kind with words of its own (Documents: "Standard") and leaves the sliders whole. */
export function ReplyStylePicker<C extends AgentStyleChoice>({ value, onChange, agent = false, own }: { value: C; onChange: (next: C) => void; agent?: boolean; own?: typeof AGENT_OWN }) {
  const key = useId();
  const custom = (patch: Partial<CustomSettings>) => onChange({ ...value, custom: { ...value.custom, ...patch } });
  const cards = own ? [own, ...PRESETS] : agent ? [AGENT_OWN, ...PRESETS] : PRESETS;
  return (
    <>
      <section aria-labelledby={`${key}-style`}>
        <h3 id={`${key}-style`}>How should it answer?</h3>
        <div className="chat-tray__styles" role="radiogroup" aria-labelledby={`${key}-style`}>
          {cards.map((preset) => {
            const { icon: Icon, tag } = LOOK[preset.name as AgentStyleName];
            const on = value.style === preset.name;
            return (
              <label key={preset.name} className={`style-card style-card--${preset.name}${on ? " is-on" : ""}`}>
                <input type="radio" name={`${key}-style`} checked={on} onChange={() => onChange({ ...value, style: preset.name })} />
                <span className="style-card__icon" aria-hidden="true"><Icon size={20} /></span>
                <span className="style-card__text"><strong>{preset.label}</strong><span>{preset.hint}</span><em>{tag}</em></span>
                <span className="style-card__check" aria-hidden="true">{on && <Check size={14} />}</span>
              </label>
            );
          })}
        </div>
      </section>

      {value.style === "custom" && (
        <section className="chat-tray__custom" role="group" aria-label="Custom settings">
          <Slider label="Creativity" ends={["Consistent", "Varied"]} range={LIMITS.temperature} value={value.custom.temperature} onChange={(temperature) => custom({ temperature })} show={(n) => n.toFixed(2)} help={agent ? "Applies to the step that writes the answer, not to the steps that choose a tool or an agent." : "Low keeps answers steady and predictable. High makes them more varied."} />
          {!agent && <Slider label="Variety of wording" ends={["Focused", "Wide"]} range={LIMITS.top_p} value={value.custom.top_p} onChange={(top_p) => custom({ top_p })} show={(n) => n.toFixed(2)} help="How many different word choices the model may consider." />}
          {!agent && <p className="chat-tray__note">Some models use only one of these two. If a model refuses both, creativity is kept and you are told.</p>}
          <Slider label="Reply length" ends={["Short", "Long"]} range={LIMITS.max_tokens} value={value.custom.max_tokens} onChange={(max_tokens) => custom({ max_tokens })} show={(n) => `about ${approxWords(n)} words at most`} help={agent ? "Asked of the agent in words. A cap that cut the answer off would break its structured steps." : "The longest reply it may write. A short limit can cut an answer off."} />
          <div><Button type="button" variant="ghost" onClick={() => onChange({ ...value, custom: DEFAULT_CUSTOM })}>Reset sliders</Button></div>
        </section>
      )}
    </>
  );
}

/** A slider that is always live: it starts where a sensible answer is and moves in steps the server accepts. */
export function Slider({ label, ends, range, value, onChange, show, help }: { label: string; ends: [string, string]; range: { min: number; max: number; step: number }; value: number; onChange: (next: number) => void; show: (value: number) => string; help: string }) {
  const id = useId();
  return (
    <div className="chat-slider">
      <div className="chat-slider__head"><label htmlFor={id}>{label}</label><span>{show(value)}</span></div>
      <input id={id} type="range" min={range.min} max={range.max} step={range.step} value={snapToStep(value, range)} onChange={(event) => onChange(snapToStep(Number(event.target.value), range))} aria-valuetext={show(value)} />
      <div className="chat-slider__ends"><span>{ends[0]}</span><span>{ends[1]}</span></div>
      <small>{help}</small>
    </div>
  );
}
