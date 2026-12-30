/** The small line under an answer: "model · 120 tokens · 1.4s · cached". Each part is left out when it is not known, and
 *  null when none is (an older answer saved before these were recorded). */
export function answerStats(source: { model?: unknown; total_tokens?: unknown; latency_s?: unknown; cached?: unknown } | null | undefined, labelOf: (name: string) => string = (name) => name): string | null {
  if (!source) return null;
  const parts: string[] = [];
  if (typeof source.model === "string" && source.model) parts.push(labelOf(source.model));
  if (typeof source.total_tokens === "number" && Number.isFinite(source.total_tokens)) parts.push(`${source.total_tokens} tokens`);
  if (typeof source.latency_s === "number" && Number.isFinite(source.latency_s)) parts.push(`${Number(source.latency_s.toFixed(2))}s`);
  if (parts.length && source.cached === true) parts.push("cached");
  return parts.length ? parts.join(" · ") : null;
}
