"use client";

import { useId, useState, type CSSProperties } from "react";

import { SlidingSegmented } from "@/components/ui/sliding-segmented";
import { formatDay, formatTokens } from "@/lib/org-usage";
import { activeDays, formatCompact, isLabelled, niceScale, SERIES, seriesValue, valueLabelled, type Day, type Series } from "@/lib/usage-view";

const KEY: Record<Series, Array<{ part: "sent" | "written"; label: string }>> = {
  all: [{ part: "sent", label: "Sent to models" }, { part: "written", label: "Written by models" }],
  sent: [{ part: "sent", label: "Sent to models" }],
  written: [{ part: "written", label: "Written by models" }]
};

/** Tokens for each day of the period, as bars on a scale a person can read: figures on the axis, gridlines, and the amount on the bar.
 *  "All" stacks what was sent under what was written; "Sent" or "Written" shows one of them on its own scale. A quiet day is a short
 *  bar, never a gap. Under the chart: what the colours mean, and on how many days anything was used. */
export function TokenChart({ days }: { days: Day[] }) {
  const id = useId();
  const [series, setSeries] = useState<Series>("all");
  const values = days.map((day) => seriesValue(day, series));
  const { top, ticks } = niceScale(Math.max(...values, 0));
  const withFigure = valueLabelled(values);
  const { active, of } = activeDays(days);
  const at = (value: number) => `${(value / top) * 100}%`;

  return (
    <section className="usage-card" aria-labelledby={`${id}-title`}>
      <header className="usage-card__head">
        <div><h2 id={`${id}-title`}>Tokens per day</h2><p>How much was used on each day of the period.</p></div>
        <SlidingSegmented label="Tokens shown" options={SERIES} value={series} onChange={setSeries} />
      </header>
      <div className="uchart">
        <div className="uchart__axis" aria-hidden="true"><div className="uchart__inner">{ticks.map((tick, index) => <span key={index} style={{ bottom: at(tick) }}>{formatCompact(tick)}</span>)}</div></div>
        <div className="uchart__main">
          <div className="uchart__area">
            <div className="uchart__inner">
              {ticks.map((tick, index) => <span key={index} className="uchart__grid" style={{ bottom: at(tick) }} aria-hidden="true" />)}
              <ol className="uchart__bars" aria-label="Tokens per day">
                {days.map((day, index) => {
                  const value = values[index];
                  const summary = `${formatDay(day.day)}: ${formatTokens(day.total_tokens)} tokens (${formatTokens(day.input_tokens)} sent, ${formatTokens(day.output_tokens)} written)`;
                  return (
                    <li key={day.day} style={{ "--i": index } as CSSProperties}>
                      {withFigure.has(index) && <span className="uchart__value" style={{ bottom: `calc(${at(value)} + 4px)` }} aria-hidden="true">{formatCompact(value)}</span>}
                      <span className={`uchart__bar uchart__bar--${value > 0 ? series : "none"}`} style={value > 0 ? { height: at(value) } : undefined}>
                        {series === "all" && value > 0 && (
                          <>
                            <span className="uchart__seg uchart__seg--written" style={{ height: `${(day.output_tokens / day.total_tokens) * 100}%` }} />
                            <span className="uchart__seg uchart__seg--sent" style={{ height: `${(day.input_tokens / day.total_tokens) * 100}%` }} />
                          </>
                        )}
                      </span>
                      <span className="uchart__tip" aria-hidden="true"><strong>{formatDay(day.day)}</strong><span>{formatTokens(day.total_tokens)} tokens</span><span>{formatTokens(day.input_tokens)} sent · {formatTokens(day.output_tokens)} written</span></span>
                      <span className="sr-only">{summary}</span>
                    </li>
                  );
                })}
              </ol>
            </div>
          </div>
          <div className="uchart__labels" aria-hidden="true">{days.map((day, index) => <span key={day.day}>{isLabelled(index, days.length) ? formatDay(day.day) : ""}</span>)}</div>
        </div>
      </div>
      <footer className="uchart__foot">
        <ul className="uchart__legend" aria-label="What the colours mean">{KEY[series].map((item) => <li key={item.part}><span className={`uchart__key uchart__key--${item.part}`} aria-hidden="true" />{item.label}</li>)}</ul>
        <span className="uchart__badge">{active} active {active === 1 ? "day" : "days"} of {of}</span>
      </footer>
    </section>
  );
}
