"use client";

import { Globe, X } from "lucide-react";

import { hostOf, type Source } from "@/lib/sources";

/** The line at the bottom of a searched answer: "Sources  example.com · other.org  3". It opens the panel that lists the pages. */
export function SourcesButton({ sources, open, onToggle, controls }: { sources: Source[]; open: boolean; onToggle: () => void; controls: string }) {
  const hosts = [...new Set(sources.map((source) => hostOf(source.url)))];
  const more = hosts.length - 3;
  return (
    <button type="button" className="sources-btn" aria-expanded={open} aria-controls={controls} onClick={onToggle} title={open ? "Hide the sources" : "Show the pages this answer used"}>
      <Globe size={14} aria-hidden="true" />
      <span>Sources</span>
      <span className="sources-btn__hosts">{hosts.slice(0, 3).join(" · ")}{more > 0 ? ` +${more}` : ""}</span>
      <span className="sources-btn__count" aria-label={`${sources.length} ${sources.length === 1 ? "source" : "sources"}`}>{sources.length}</span>
    </button>
  );
}

/** One page: its title, and the site under it. Opens in a new tab. */
function SourceLink({ source }: { source: Source }) {
  return (
    <a className="sources-panel__link" href={source.url} target="_blank" rel="noreferrer noopener">
      <span className="sources-panel__title">{source.title}</span>
      <span className="sources-panel__host">{hostOf(source.url)}</span>
    </a>
  );
}

/** The pages an answer used, in a panel over the right of the conversation, the same panel the bookmarks use. It does not take focus: it is
 *  something to look at beside the answer, not a dialog. */
export function SourcesPanel({ id, sources, onClose }: { id: string; sources: Source[]; onClose: () => void }) {
  return (
    <aside id={id} className="bookmarks-panel sources-panel" aria-label="Sources" onKeyDown={(event) => { if (event.key === "Escape") onClose(); }}>
      <header className="bookmarks-panel__head">
        <h2><Globe size={15} aria-hidden="true" />Sources</h2>
        <button type="button" className="bookmarks-panel__close" onClick={onClose} aria-label="Close sources"><X size={16} aria-hidden="true" /></button>
      </header>
      <p className="sources-panel__note">The pages this answer used. Each opens in a new tab.</p>
      <ol className="bookmarks-panel__list sources-panel__list">
        {sources.map((source) => <li key={source.url}><SourceLink source={source} /></li>)}
      </ol>
    </aside>
  );
}

/** The same pages as a plain list under an answer, for a screen with no panel (a saved conversation opened to read). */
export function SourceList({ sources }: { sources: Source[] }) {
  if (!sources.length) return null;
  return (
    <div className="sources-list">
      <strong><Globe size={13} aria-hidden="true" /> Sources</strong>
      <ol>{sources.map((source) => <li key={source.url}><a href={source.url} target="_blank" rel="noreferrer noopener">{source.title}</a> <small>{hostOf(source.url)}</small></li>)}</ol>
    </div>
  );
}
