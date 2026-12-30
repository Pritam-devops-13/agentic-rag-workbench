/** The pages a web-searched answer cites. They come from the server as `sources` on an answer's `done` event and on a saved message's
 *  metadata; whatever arrives is checked here before it is drawn as a link. */

export type Source = { title: string; url: string };

const MAX_SOURCES = 20;

/** The site a page is on, for the line under its title: "www.example.com/news" is "example.com". */
export function hostOf(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url;
  }
}

/** The sources in a value the server sent: only entries with an address that is a plain web page (never `javascript:` and the like),
 *  each once, with the site's name for a title that is missing. Anything else gives an empty list. */
export function sourcesFrom(value: unknown): Source[] {
  if (!Array.isArray(value)) return [];
  const found: Source[] = [];
  const seen = new Set<string>();
  for (const entry of value) {
    if (typeof entry !== "object" || entry === null) continue;
    const { title, url } = entry as { title?: unknown; url?: unknown };
    if (typeof url !== "string" || seen.has(url)) continue;
    let protocol = "";
    try {
      protocol = new URL(url).protocol;
    } catch {
      continue;
    }
    if (protocol !== "http:" && protocol !== "https:") continue;
    seen.add(url);
    found.push({ title: typeof title === "string" && title.trim() ? title.trim() : hostOf(url), url });
    if (found.length >= MAX_SOURCES) break;
  }
  return found;
}

/** What the search did for an answer, from its `web_search` field: how many searches ran, and whether the search itself failed (the
 *  answer is then from the model's own knowledge). Null when the answer was not searched. */
export function searchFrom(value: unknown): { searches: number; failed: boolean } | null {
  if (typeof value !== "object" || value === null) return null;
  const { searches, failed } = value as { searches?: unknown; failed?: unknown };
  return { searches: typeof searches === "number" ? searches : 0, failed: failed === true };
}
