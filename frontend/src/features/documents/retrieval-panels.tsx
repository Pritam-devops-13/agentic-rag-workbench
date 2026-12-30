"use client";

import { BookOpen, Check, Scale, Target, type LucideIcon } from "lucide-react";
import { useId } from "react";

import { Button } from "@/components/ui/button";
import { Slider } from "@/features/chat/chat-settings";
import {
  type Cut, type SearchChoice, MIN_MATCH_STEP, OVERLAP_STEP, SIZE_STEP, SPLIT_PRESETS, STANDARD_SPLIT,
  activePreset, approxWords, clampCut, defaultCut, defaultSearch, describeCut, maxOverlap, minMatchHint, minMatchLabel, n, overlapAdvice,
  overlapPercent, passageTokens, sameSearch
} from "@/lib/retrieval-settings";
import type { RetrievalOptions } from "@/lib/types";

const LOOK = {
  standard: { icon: Scale, tone: "balanced", tag: "Default" },
  short: { icon: Target, tone: "precise", tag: "Pinpoint" },
  long: { icon: BookOpen, tone: "creative", tag: "Broad" }
} satisfies Record<string, { icon: LucideIcon; tone: string; tag: string }>;

/** How new uploads are cut into passages, chosen before the upload. Quick settings in plain words, and two sliders for anything between.
 *  The overlap slider's ceiling follows the passage length (a quarter of it at most), so the pair can never be one the server refuses.
 *  `value` is null for the standard: nothing is sent and the server applies its own. */
export function SplittingPanel({ id, options, value, onChange, onClose }: { id: string; options: RetrievalOptions; value: Cut | null; onChange: (next: Cut | null) => void; onClose: () => void }) {
  const key = useId();
  const cut = value ?? defaultCut(options);
  const active = activePreset(value, options);
  const advice = overlapAdvice(cut, options);
  const cards = [{ id: "standard" as const, label: STANDARD_SPLIT.label, hint: STANDARD_SPLIT.hint, cut: null }, ...SPLIT_PRESETS.map((preset) => ({ ...preset, cut: clampCut(preset.cut, options) }))];
  const move = (patch: Partial<Cut>) => onChange(clampCut({ ...cut, ...patch }, options));
  return (
    <section id={id} className="document-style document-splitting" aria-label="Document splitting" onKeyDown={(event) => { if (event.key === "Escape") onClose(); }}>
      <p className="document-style__lead">How the files you upload next are cut into passages. Files already indexed keep the way they were cut. To cut one again, upload it again with new settings: it becomes a new version with new passages.</p>
      <section aria-labelledby={`${key}-split`}>
        <h3 id={`${key}-split`}>How should documents be split?</h3>
        <div className="chat-tray__styles" role="radiogroup" aria-labelledby={`${key}-split`}>
          {cards.map((card) => {
            const { icon: Icon, tone, tag } = LOOK[card.id];
            const on = active === card.id;
            return (
              <label key={card.id} className={`style-card style-card--${tone}${on ? " is-on" : ""}`}>
                <input type="radio" name={`${key}-split`} checked={on} onChange={() => onChange(card.cut)} />
                <span className="style-card__icon" aria-hidden="true"><Icon size={20} /></span>
                <span className="style-card__text"><strong>{card.label}</strong><span>{card.hint}</span><em>{tag}</em></span>
                <span className="style-card__check" aria-hidden="true">{on && <Check size={14} />}</span>
              </label>
            );
          })}
        </div>
      </section>
      <section className="chat-tray__custom" role="group" aria-label="Passage settings">
        <Slider label="Passage length" ends={["Short", "Long"]} range={{ min: options.chunk_size_min, max: options.chunk_size_max, step: SIZE_STEP }} value={cut.size} onChange={(size) => move({ size })}
          show={(size) => `${n(size)} characters · about ${n(approxWords(size, options))} words`} help="Shorter passages pinpoint a fact; longer ones keep more of what surrounds it. Common starting points are 256 to 512 tokens (about 1,000 to 2,000 characters)." />
        <Slider label="Overlap" ends={["None", `${Math.round(options.max_overlap_share * 100)}% of the length`]} range={{ min: 0, max: maxOverlap(cut.size, options), step: OVERLAP_STEP }} value={cut.overlap} onChange={(overlap) => move({ overlap })}
          show={(overlap) => (overlap === 0 ? "none" : `${n(overlap)} characters · ${overlapPercent({ size: cut.size, overlap })}%`)} help={`The end of one passage repeated at the start of the next, so an idea on a boundary is not lost. It can never be more than ${Math.round(options.max_overlap_share * 100)}% of the passage length, so its ceiling moves with the length.`} />
        <p className="chat-tray__note" role="status">{describeCut(cut, options)}</p>
        {advice && <p className="chat-tray__note chat-tray__note--advice" role="status">{advice}</p>}
        <div><Button type="button" variant="ghost" disabled={value === null} onClick={() => onChange(null)}>Reset to standard</Button></div>
      </section>
    </section>
  );
}

/** How a question looks for passages: how many to use, and the least a passage must match. Both are sent with the next question; a
 *  value left at its default is not sent. */
export function SearchPanel({ id, options, value, onChange, onClose }: { id: string; options: RetrievalOptions; value: SearchChoice | null; onChange: (next: SearchChoice | null) => void; onClose: () => void }) {
  const choice = value ?? defaultSearch(options);
  const set = (patch: Partial<SearchChoice>) => { const next = { ...choice, ...patch }; onChange(sameSearch(next, defaultSearch(options)) ? null : next); };
  return (
    <section id={id} className="document-style document-search" aria-label="Search settings" onKeyDown={(event) => { if (event.key === "Escape") onClose(); }}>
      <p className="document-style__lead">How a question looks for passages in your documents. Applies to your next question and is remembered in this browser. The answer is still drawn from your documents only, with its sources.</p>
      <section className="chat-tray__custom" role="group" aria-label="Search">
        <Slider label="Passages to use" ends={["Fewer", "More"]} range={{ min: 1, max: options.top_k_max, step: 1 }} value={choice.topK} onChange={(topK) => set({ topK })}
          show={(topK) => `${topK} ${topK === 1 ? "passage" : "passages"}`} help={`More passages give the answer more to draw on, and cost more: up to about ${n(passageTokens(choice.topK, options))} tokens of passages are sent with each question, at the standard passage length.`} />
        <Slider label="Minimum match" ends={["Off", "Strict"]} range={{ min: 0, max: 100, step: MIN_MATCH_STEP }} value={choice.minMatch} onChange={(minMatch) => set({ minMatch })} show={minMatchLabel} help={minMatchHint(choice.minMatch)} />
        <div><Button type="button" variant="ghost" disabled={value === null} onClick={() => onChange(null)}>Reset search settings</Button></div>
      </section>
    </section>
  );
}
