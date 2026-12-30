import { useId } from "react";

import { buildSlices, percentLabel, segmentPath, type ShareItem } from "@/lib/share-donut";

const SIZE = 180;
const CENTER = SIZE / 2;

/** Which share of the whole each item is (which models dominate use). A donut for the shape, and the same numbers beside it in a
 *  list, because a ring alone cannot be read to the percent. Shared by the administrator's Analytics (tokens) and the supervisor's
 *  Usage (dollars): ``format`` turns a value into words. */
export function ShareDonut({ title, items, format, total, note }: { title: string; items: ShareItem[]; format: (value: number) => string; /** The words in the middle of the ring, under "Total". */ total: string; note?: string }) {
  const id = useId();
  const slices = buildSlices(items);
  return (
    <section className="analytics-section share-donut" aria-labelledby={`${id}-title`}>
      <h2 id={`${id}-title`}>{title}</h2>
      {slices.length === 0 ? <p className="analytics-note">Nothing to share out yet.</p> : (
        <div className="share-donut__body">
          <svg viewBox={`0 0 ${SIZE} ${SIZE}`} role="img" aria-label={`${title}: ${slices.map((slice) => `${slice.label} ${percentLabel(slice.fraction)}`).join(", ")}`}>
            {slices.map((slice) => <path key={slice.label} d={segmentPath(CENTER, CENTER, 84, 54, slice.start, slice.end)} fill={slice.color} stroke="white" strokeWidth={slices.length > 1 ? 2 : 0}><title>{`${slice.label}: ${format(slice.value)} (${percentLabel(slice.fraction)})`}</title></path>)}
            <text className="share-donut__total" x={CENTER} y={CENTER - 2} textAnchor="middle">{total}</text>
            <text className="share-donut__caption" x={CENTER} y={CENTER + 16} textAnchor="middle">in total</text>
          </svg>
          <ul className="share-donut__legend" aria-label={`${title}, as a list`}>
            {slices.map((slice) => <li key={slice.label}><span className="share-donut__swatch" style={{ background: slice.color }} aria-hidden="true" /><span className="share-donut__name">{slice.label}</span><span className="share-donut__value">{format(slice.value)}</span><strong>{percentLabel(slice.fraction)}</strong></li>)}
          </ul>
        </div>
      )}
      {note && <p className="analytics-note">{note}</p>}
    </section>
  );
}
