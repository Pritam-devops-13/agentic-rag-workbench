"use client";

import { ChevronDown, ChevronRight } from "lucide-react";
import { Fragment, useId, useRef, useState, type CSSProperties, type KeyboardEvent } from "react";

import { SearchField } from "@/components/ui/search-field";
import { useActiveBox } from "@/hooks/use-active-box";
import { barWidth, formatShare, formatTokens, type UsageTotals } from "@/lib/org-usage";
import { formatUsd } from "@/lib/platform-usage";
import { filterRows } from "@/lib/usage-view";

/** How many rows a view shows to start with; the rest are one click away. */
export const INITIAL_ROWS = 5;

export type BreakdownRow = {
  key: string;
  label: string;
  /** A second line under the name (an e-mail address, what "no workspace" means). */
  note?: string;
  /** ``cost_usd`` and ``unpriced_calls`` are there on the supervisor's pages, where a view shows money. */
  usage: UsageTotals & { cost_usd?: number; unpriced_calls?: number };
  /** Rows inside this one (the people of a workspace), shown when it is opened. Their share is of this row. */
  children?: BreakdownRow[];
};

export type BreakdownView = {
  key: string;
  /** The tab ("By model"). */
  tab: string;
  /** The heading of the name column ("Model"). */
  first: string;
  /** What the rows are, in the plural ("people") and one of them ("person"): for the count, the search and the empty search. */
  noun: string;
  singular: string;
  /** For assistive technology: what the table is. */
  caption: string;
  rows: BreakdownRow[];
  /** The total the shares are of. */
  whole: number;
  /** What a row's children are, in the plural, when it has any ("people"). */
  childNoun?: string;
  /** Show what each row cost (the platform supervisor's pages; an organization's own administrators see tokens only). */
  money?: boolean;
};

function Cells({ row, whole, money }: { row: BreakdownRow; whole: number; money: boolean }) {
  return (
    <>
      <td className="num u-split">{formatTokens(row.usage.input_tokens)}</td>
      <td className="num u-split">{formatTokens(row.usage.output_tokens)}</td>
      <td className="num"><strong>{formatTokens(row.usage.total_tokens)}</strong></td>
      <td className="num u-calls">{formatTokens(row.usage.calls)}</td>
      {money && <td className="num">{formatUsd(row.usage.cost_usd ?? 0)}{(row.usage.unpriced_calls ?? 0) > 0 && <small className="usage-sub">{formatTokens(row.usage.unpriced_calls ?? 0)} unpriced</small>}</td>}
      <td className="num"><span className="ushare"><span className="ushare__pct">{formatShare(row.usage.total_tokens, whole)}</span><span className="ushare__bar" aria-hidden="true"><span style={{ width: `${barWidth(row.usage.total_tokens, whole)}%` }} /></span></span></td>
    </>
  );
}

/** The use of tokens in one card, by model, by workspace or by person: pick the view with a tab (the underline glides to it), search it
 *  and see its first rows and the rest on request. A row may open to show what it is made of. The columns have fixed
 *  widths so the views line up with one another, and a card too narrow for six columns drops Calls first, then Sent and Written. */
export function UsageBreakdown({ views }: { views: BreakdownView[] }) {
  const id = useId();
  const [current, setCurrent] = useState(views[0].key);
  const view = views.find((item) => item.key === current) ?? views[0];
  const [query, setQuery] = useState("");
  const [all, setAll] = useState(false);
  const [open, setOpen] = useState<Set<string>>(new Set());
  const { ref, box, ready } = useActiveBox<HTMLDivElement>('[role="tab"][aria-selected="true"]', view.key);
  const tabs = useRef<Array<HTMLButtonElement | null>>([]);

  /** A view starts fresh: what was typed, folded or opened in the last one is not carried over. */
  function choose(key: string) {
    if (key === view.key) return;
    setCurrent(key);
    setQuery("");
    setAll(false);
    setOpen(new Set());
  }

  /** Arrow keys, Home and End move between the tabs, as in any tab list; only the chosen tab is a tab stop. */
  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const at = views.findIndex((item) => item.key === view.key);
    const next = event.key === "ArrowRight" ? (at + 1) % views.length : event.key === "ArrowLeft" ? (at - 1 + views.length) % views.length : event.key === "Home" ? 0 : event.key === "End" ? views.length - 1 : null;
    if (next === null) return;
    event.preventDefault();
    choose(views[next].key);
    tabs.current[next]?.focus();
  }

  const searching = query.trim() !== "";
  const matches = searching ? filterRows(view.rows, query) : view.rows;
  const shown = searching || all ? matches : matches.slice(0, INITIAL_ROWS);
  const toggle = (key: string) => setOpen((currentOpen) => { const next = new Set(currentOpen); if (next.has(key)) next.delete(key); else next.add(key); return next; });
  const total = view.rows.length;
  const money = view.money === true;
  const count = shown.length === total ? `Showing ${total} ${total === 1 ? view.singular : view.noun}` : `Showing ${shown.length} of ${total} ${view.noun}`;

  return (
    <section className="usage-card" aria-labelledby={`${id}-title`}>
      <header className="usage-card__head">
        <div><h2 id={`${id}-title`}>Usage breakdown</h2><p>The same use of tokens, by model, by workspace or by person.</p></div>
        {/* With only a handful of rows there is nothing to search: the header does not change height without it, so the card stays still. */}
        {total > INITIAL_ROWS && <SearchField label={`Search ${view.noun}`} value={query} onChange={setQuery} />}
      </header>
      <div ref={ref} className={`utabs${box ? " has-bar" : ""}${ready ? " is-ready" : ""}`} role="tablist" aria-label="Usage breakdown views" onKeyDown={onKeyDown}>
        {box && <span className="utabs__bar" aria-hidden="true" style={{ width: box.width, transform: `translateX(${box.left}px)` }} />}
        {views.map((item, index) => (
          <button key={item.key} ref={(node) => { tabs.current[index] = node; }} type="button" role="tab" id={`${id}-tab-${item.key}`} aria-selected={item.key === view.key} aria-controls={`${id}-panel`} tabIndex={item.key === view.key ? 0 : -1} onClick={() => choose(item.key)}>{item.tab}</button>
        ))}
      </div>
      {/* Keyed by the view, so that a new view's rows come in again instead of changing under the eye. */}
      <div key={view.key} role="tabpanel" id={`${id}-panel`} aria-labelledby={`${id}-tab-${view.key}`} className="ubreak-panel">
        {total === 0 ? <p className="usage-card__empty">No {view.noun} used tokens in this period.</p> : shown.length === 0 ? <p className="usage-card__empty">No {view.noun} match “{query.trim()}”.</p> : (
          <table className={`ubreak${money ? " ubreak--cost" : ""}`}>
            <caption className="sr-only">{view.caption}</caption>
            <colgroup><col /><col className="u-split" /><col className="u-split" /><col /><col className="u-calls" />{money && <col />}<col /></colgroup>
            <thead><tr><th scope="col">{view.first}</th><th scope="col" className="num u-split">Sent</th><th scope="col" className="num u-split">Written</th><th scope="col" className="num">Total</th><th scope="col" className="num u-calls">Calls</th>{money && <th scope="col" className="num">Cost</th>}<th scope="col" className="num">Share</th></tr></thead>
            <tbody>
              {shown.map((row, position) => {
                const expanded = open.has(row.key);
                const expandable = (row.children?.length ?? 0) > 0;
                return (
                  <Fragment key={row.key}>
                    <tr className="ubreak__row" style={{ "--i": Math.min(position, 12) } as CSSProperties}>
                      <th scope="row">
                        <span className="ubreak__name">
                          {expandable && (
                            <button type="button" className="usage-toggle" aria-expanded={expanded} aria-label={`${expanded ? "Hide" : "Show"} ${view.childNoun ?? "details"} in ${row.label}`} onClick={() => toggle(row.key)}>{expanded ? <ChevronDown size={15} /> : <ChevronRight size={15} />}</button>
                          )}
                          <span>{row.label}</span>
                        </span>
                        {row.note && <small>{row.note}</small>}
                      </th>
                      <Cells row={row} whole={view.whole} money={money} />
                    </tr>
                    {expanded && row.children?.map((child) => (
                      <tr key={`${row.key}:${child.key}`} className="ubreak__row ubreak__row--nested">
                        <th scope="row"><span className="ubreak__name"><span>{child.label}</span></span>{child.note && <small>{child.note}</small>}</th>
                        <Cells row={child} whole={row.usage.total_tokens} money={money} />
                      </tr>
                    ))}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        )}
        <footer className="ubreak__foot">
          <span>{total === 0 ? "" : count}</span>
          {!searching && total > INITIAL_ROWS && <button type="button" className="ubreak__action" aria-expanded={all} onClick={() => setAll(!all)}>{all ? `Show the top ${INITIAL_ROWS}` : `Show all ${total}`}</button>}
        </footer>
      </div>
    </section>
  );
}
