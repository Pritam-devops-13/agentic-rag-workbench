"use client";

import { useEffect, useRef, useState } from "react";

import { priceText, type ModelInfo } from "@/lib/limits";

/** More than this many models and a search box and select-all are worth having. */
export const TOOLBAR_FROM = 6;

/** The models a supervisor can allow, one row each: the provider's own id first (the name the app uses beside it when it differs),
 *  then provider and price. Used by an organization's Limits & Models and by the platform's default models, so they match.
 *  ``isOn`` says whether a model is allowed; ``readOnly`` shows that without letting it be changed (an organization that follows the
 *  default). ``status`` is an optional small note on each row. ``onSetAll`` turns every model on or off at once. */
export function ModelAccessList({ available, details, isOn, readOnly, onToggle, onSetAll, status }: {
  available: string[];
  details: ModelInfo[] | undefined;
  isOn: (model: string) => boolean;
  readOnly: boolean;
  onToggle: (model: string) => void;
  onSetAll?: (on: boolean) => void;
  status?: (model: string, on: boolean) => string | null;
}) {
  const [search, setSearch] = useState("");
  const master = useRef<HTMLInputElement>(null);
  const info = new Map((details ?? []).map((model) => [model.name, model]));
  const many = available.length > TOOLBAR_FROM;
  const selected = available.filter(isOn).length;
  const needle = search.trim().toLowerCase();
  const shown = needle === "" ? available : available.filter((model) => `${model} ${info.get(model)?.model_id ?? ""}`.toLowerCase().includes(needle));

  // "Some, not all": the browser has no attribute for it.
  useEffect(() => { if (master.current) master.current.indeterminate = selected > 0 && selected < available.length; }, [selected, available.length]);

  if (available.length === 0) return <p className="muted">The platform offers no models yet.</p>;
  return (
    <div className="model-access-list">
      {many && <input type="search" className="limits-search" aria-label="Search models" placeholder="Search models…" value={search} onChange={(event) => setSearch(event.target.value)} />}
      <div className="model-rows" role="group" aria-label="Models">
        {many && !readOnly && onSetAll && (
          <div className="model-row model-row--head">
            <label><input ref={master} type="checkbox" aria-label="Select all models" checked={selected === available.length} onChange={(event) => onSetAll(event.target.checked)} /> Model</label>
            <span className="model-row__meta"><small>{selected} of {available.length} selected</small></span>
          </div>
        )}
        {shown.map((model) => {
          const on = isOn(model);
          const details = info.get(model);
          // The provider's own id is what the supervisor knows a model by; the name the app uses for it stays beside it.
          const shownId = details?.model_id ?? model;
          const note = status?.(model, on);
          return (
            <div key={model} className="model-row">
              <label><input type="checkbox" checked={on} disabled={readOnly} onChange={() => onToggle(model)} /> {shownId}</label>
              <span className="model-row__meta">
                {shownId !== model && <small className="model-row__name">{model}</small>}
                {details?.provider && <span className="provider-chip">{details.provider}</span>}
                {priceText(details) && <small>{priceText(details)}</small>}
                {note && <small>{note}</small>}
              </span>
            </div>
          );
        })}
        {shown.length === 0 && <p className="muted model-rows__none">No model matches “{search}”.</p>}
      </div>
    </div>
  );
}
