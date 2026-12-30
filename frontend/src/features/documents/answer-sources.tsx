"use client";

import { Search } from "lucide-react";
import Link from "next/link";

import { viewSources } from "@/lib/document-sources";
import type { DocumentCitation } from "@/lib/document-chat";

export const NO_PASSAGE_TEXT = "The passage text is not kept in saved conversations. Open the document to read it.";

function Passage({ citation, number }: { citation: DocumentCitation; number: number }) {
  return (
    <details>
      <summary><Search size={14} />[{number}] {citation.filename} · {citation.page_number ? `Page ${citation.page_number}` : citation.location}</summary>
      {citation.excerpt ? <p>{citation.excerpt}</p> : <p className="citations-note">{NO_PASSAGE_TEXT}</p>}
      {citation.document_id && <Link className="citation-link" href={`/app/documents/${encodeURIComponent(citation.document_id)}`}>Open {citation.filename}{citation.version ? ` (v${citation.version})` : ""}</Link>}
    </details>
  );
}

/** What an answer stands on: the passages it cites, under "Sources". Passages that were searched and are not cited stay one click
 *  away under their own label, so the list never claims support the answer does not have. Each keeps its number, which is the
 *  one the answer's text uses. A passage read back from a saved conversation has no text, and says so when opened. */
export function AnswerSources({ citations }: { citations: DocumentCitation[] }) {
  const view = viewSources(citations);
  if (view.listed.length === 0) return null;
  const keyOf = ({ number, source }: { number: number; source: DocumentCitation }) => `${source.chunk_id ?? source.filename}-${number}`;
  return (
    <div className="citations">
      <strong>{view.heading}</strong>
      {view.note && <p className="citations-note">{view.note}</p>}
      {view.listed.map((slot) => <Passage key={keyOf(slot)} citation={slot.source} number={slot.number} />)}
      {view.alsoSearched.length > 0 && (
        <details className="citations-more">
          <summary>Also searched, not cited in the answer ({view.alsoSearched.length})</summary>
          <div className="citations-more__list">
            {view.alsoSearched.map((slot) => <Passage key={keyOf(slot)} citation={slot.source} number={slot.number} />)}
          </div>
        </details>
      )}
    </div>
  );
}
