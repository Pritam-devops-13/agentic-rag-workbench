/** The slices of a share-of-total donut: the biggest few by name and everything else as one "Other", so a long tail of small models
 *  never turns into a ring of slivers. Pure; the component only draws what this returns. */

export const MAX_SLICES = 5;
export const OTHER = "Other";

/** Distinct from one another and from the page: a green for the first, then blue, amber, violet and teal; grey is always "Other". */
export const PALETTE = ["#0b7f55", "#3b6fd4", "#d9892b", "#8a5cc7", "#1b9aaa"];
export const OTHER_COLOR = "#9aa5a0";

export type ShareItem = { label: string; value: number };
export type Slice = { label: string; value: number; fraction: number; color: string; start: number; end: number };

/** The positive items, largest first, the first ``max`` kept and the rest summed into "Other". Fractions add up to 1; ``start`` and
 *  ``end`` are fractions of the circle (0 to 1, clockwise from the top). */
export function buildSlices(items: ShareItem[], max = MAX_SLICES): Slice[] {
  const positive = items.filter((item) => item.value > 0 && Number.isFinite(item.value)).sort((a, b) => b.value - a.value || a.label.localeCompare(b.label));
  const total = positive.reduce((sum, item) => sum + item.value, 0);
  if (total <= 0) return [];
  // One too many to show by name is cheaper to show than to hide behind "Other": a lone leftover keeps its own name.
  const named = positive.length > max + 1 ? positive.slice(0, max) : positive;
  const rest = positive.slice(named.length);
  const parts: Array<ShareItem & { color: string }> = named.map((item, n) => ({ ...item, color: PALETTE[n % PALETTE.length] }));
  if (rest.length > 0) parts.push({ label: OTHER, value: rest.reduce((sum, item) => sum + item.value, 0), color: OTHER_COLOR });
  let at = 0;
  return parts.map((part) => {
    const fraction = part.value / total;
    const slice = { label: part.label, value: part.value, fraction, color: part.color, start: at, end: at + fraction };
    at += fraction;
    return slice;
  });
}

/** "52%", or "<1%" for a sliver, so a real share never shows as 0%. */
export function percentLabel(fraction: number): string {
  const percent = fraction * 100;
  if (percent > 0 && percent < 1) return "<1%";
  return `${Math.round(percent)}%`;
}

const polar = (cx: number, cy: number, r: number, fraction: number) => {
  const angle = fraction * 2 * Math.PI - Math.PI / 2; // 0 is the top, clockwise
  return [cx + r * Math.cos(angle), cy + r * Math.sin(angle)] as const;
};

/** The outline of one ring segment. A whole ring (one slice) is drawn as two halves, because one arc cannot start and end at the
 *  same point. */
export function segmentPath(cx: number, cy: number, outer: number, inner: number, start: number, end: number): string {
  if (end - start >= 0.9999) return `${segmentPath(cx, cy, outer, inner, start, start + 0.5)} ${segmentPath(cx, cy, outer, inner, start + 0.5, start + 1)}`;
  const [x1, y1] = polar(cx, cy, outer, start);
  const [x2, y2] = polar(cx, cy, outer, end);
  const [x3, y3] = polar(cx, cy, inner, end);
  const [x4, y4] = polar(cx, cy, inner, start);
  const large = end - start > 0.5 ? 1 : 0;
  const f = (n: number) => n.toFixed(2);
  return `M${f(x1)},${f(y1)} A${outer},${outer} 0 ${large} 1 ${f(x2)},${f(y2)} L${f(x3)},${f(y3)} A${inner},${inner} 0 ${large} 0 ${f(x4)},${f(y4)} Z`;
}
