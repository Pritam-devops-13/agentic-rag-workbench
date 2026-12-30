"use client";

import { ArrowLeft, Download, GitCompare, History, LoaderCircle, RefreshCw } from "lucide-react";
import Link from "next/link";
import { Fragment, useCallback, useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { Skeleton } from "@/components/ui/skeleton";
import { ApiError, apiRequest } from "@/lib/api";
import { eventLabel, formatBytes, formatDateTime } from "@/lib/format";
import { splitLabel } from "@/lib/retrieval-settings";
import type { DiffChunk, DocumentEvent, DocumentRecord, DocumentVersion, VersionDiff, VersionState } from "@/lib/types";

type VersionAction = "publish" | "rollback" | "discard";

const STATE_LABEL: Record<VersionState, string> = {
  draft: "Draft",
  published: "Published",
  superseded: "Replaced",
  withdrawn: "Withdrawn",
  discarded: "Discarded"
};

const DONE: Record<VersionAction, (version: number) => string> = {
  publish: (version) => `Version ${version} is published.`,
  rollback: (version) => `Rolled back: the content of version ${version} is published again as a new version.`,
  discard: (version) => `Draft version ${version} was discarded.`
};

const CONFIRMATION: Record<VersionAction, (version: number) => { question: string; confirm: string }> = {
  publish: (version) => ({
    question: `Publish version ${version}? The assistant will start answering from it.`,
    confirm: "Publish"
  }),
  rollback: (version) => ({
    question: `Roll back to version ${version}? Its content is published again as a new version. Nothing is deleted.`,
    confirm: "Roll back"
  }),
  discard: (version) => ({
    question: `Discard draft version ${version}? It is never used for answers and cannot be brought back.`,
    confirm: "Discard"
  })
};

const base = (documentId: string) => `/rag/documents/${encodeURIComponent(documentId)}`;

export default function DocumentVersionsPage({ documentId }: { documentId: string }) {
  const [record, setRecord] = useState<DocumentRecord | null>(null);
  const [versions, setVersions] = useState<DocumentVersion[]>([]);
  const [events, setEvents] = useState<DocumentEvent[]>([]);
  const [loading, setLoading] = useState(true);
  const [missing, setMissing] = useState(false);
  const [notice, setNotice] = useState<{ tone: "success" | "error"; text: string } | null>(null);
  const [pending, setPending] = useState<{ action: VersionAction; version: number } | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [documents, history, ledger] = await Promise.all([
        apiRequest<DocumentRecord[]>("/rag/documents"),
        apiRequest<DocumentVersion[]>(`${base(documentId)}/versions`),
        apiRequest<DocumentEvent[]>(`${base(documentId)}/events`)
      ]);
      setRecord(documents.find((item) => item.document_id === documentId) ?? null);
      setVersions([...history].sort((a, b) => b.version - a.version));
      setEvents([...ledger].sort((a, b) => b.seq - a.seq));
      setMissing(false);
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 404) setMissing(true);
      else setNotice({ tone: "error", text: caught instanceof Error ? caught.message : "The history could not be loaded." });
    } finally {
      setLoading(false);
    }
  }, [documentId]);

  useEffect(() => {
    queueMicrotask(() => void load());
  }, [load]);

  async function perform(action: VersionAction, version: number) {
    setBusy(true);
    setNotice(null);
    const path = `${base(documentId)}/versions/${version}`;
    try {
      if (action === "discard") await apiRequest<void>(path, { method: "DELETE" });
      else await apiRequest<DocumentRecord>(`${path}/${action}`, { method: "POST" });
      setPending(null);
      setNotice({ tone: "success", text: DONE[action](version) });
      await load();
    } catch (caught) {
      setNotice({ tone: "error", text: caught instanceof Error ? caught.message : "The change could not be made." });
    } finally {
      setBusy(false);
    }
  }

  const name = record?.filename ?? versions[0]?.filename ?? "Document";
  const can = record?.can;
  const latest = versions[0];
  const draftWaiting = latest?.state === "draft";

  return (
    <div className="page-stack">
      <Link className="back-link" href="/app/documents">
        <ArrowLeft size={15} aria-hidden="true" /> Documents
      </Link>
      <header className="page-heading">
        <div>
          <span className="eyebrow">Version history</span>
          <h1>{loading && !versions.length ? "Loading…" : name}</h1>
          {record && (
            <p>
              Published version {record.published_version ?? "none"} · latest version {record.latest_version} ·{" "}
              {formatBytes(record.size_bytes)}
              {record.page_count ? ` · ${record.page_count} pages` : ""}
            </p>
          )}
        </div>
        <Button variant="secondary" onClick={() => void load()} disabled={loading} icon={<RefreshCw className={loading ? "spin" : ""} size={16} />}>
          Refresh
        </Button>
      </header>

      {notice && (
        <Notice tone={notice.tone} onDismiss={() => setNotice(null)}>
          {notice.text}
        </Notice>
      )}
      {missing && (
        <Notice tone="error">This document was not found, or you do not have access to its history.</Notice>
      )}
      {draftWaiting && latest && (
        <Notice tone="success">
          {can?.publish
            ? `Version ${latest.version} is a draft. It is not used for answers until you publish it.`
            : `Version ${latest.version} is a draft. It is used for answers once an administrator publishes it.`}
        </Notice>
      )}

      {!missing && (
        <section className="version-card" aria-label="Versions">
          <div className="section-heading">
            <div>
              <h2>Versions</h2>
              <p>{versions.length} {versions.length === 1 ? "version" : "versions"}, newest first</p>
            </div>
          </div>
          {loading && !versions.length ? (
            <div className="document-skeletons">
              {[0, 1, 2].map((item) => (
                <div className="document-skeleton" key={item}>
                  <Skeleton className="skeleton--square" />
                  <span>
                    <Skeleton />
                    <Skeleton className="skeleton--short" />
                  </span>
                </div>
              ))}
            </div>
          ) : (
            <div className="table-scroll">
              <table className="version-table">
                <thead>
                  <tr>
                    <th scope="col">Version</th>
                    <th scope="col">Uploaded</th>
                    <th scope="col">Size</th>
                    <th scope="col">Content</th>
                    <th scope="col">Passages</th>
                    <th scope="col">
                      <span className="sr-only">Actions</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {versions.map((version) => (
                    <VersionRow
                      key={version.version}
                      documentId={documentId}
                      version={version}
                      canPublish={Boolean(can?.publish)}
                      canUpdate={Boolean(can?.update)}
                      pending={pending?.version === version.version ? pending.action : null}
                      busy={busy}
                      onAsk={(action) => setPending({ action, version: version.version })}
                      onCancel={() => setPending(null)}
                      onConfirm={(action) => void perform(action, version.version)}
                    />
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      {versions.length > 1 && <ComparePanel documentId={documentId} versions={versions} />}

      {!missing && (
        <section className="version-card" aria-label="Activity">
          <div className="section-heading">
            <div>
              <h2>Activity</h2>
              <p>Every change to this document, in order</p>
            </div>
          </div>
          {events.length ? (
            <ol className="activity-list">
              {events.map((event) => (
                <li key={event.seq}>
                  <span className="activity-icon" aria-hidden="true">
                    <History size={14} />
                  </span>
                  <div>
                    <strong>
                      {eventLabel(event.event)}
                      {event.version ? ` · version ${event.version}` : ""}
                    </strong>
                    <small>
                      {event.actor_role ?? "unknown role"} · {formatDateTime(event.created_at)}
                    </small>
                  </div>
                </li>
              ))}
            </ol>
          ) : (
            !loading && <p className="muted">No activity recorded.</p>
          )}
        </section>
      )}
    </div>
  );
}

function VersionRow({
  documentId,
  version,
  canPublish,
  canUpdate,
  pending,
  busy,
  onAsk,
  onCancel,
  onConfirm
}: {
  documentId: string;
  version: DocumentVersion;
  canPublish: boolean;
  canUpdate: boolean;
  pending: VersionAction | null;
  busy: boolean;
  onAsk: (action: VersionAction) => void;
  onCancel: () => void;
  onConfirm: (action: VersionAction) => void;
}) {
  const isDraft = version.state === "draft";
  const canRollBack = canPublish && (version.state === "superseded" || version.state === "withdrawn");
  const confirmation = pending ? CONFIRMATION[pending](version.version) : null;
  return (
    <Fragment>
      <tr>
        <th scope="row">
          <span className="version-number">v{version.version}</span>
          <span className={`version-state version-state--${version.state}`}>{STATE_LABEL[version.state]}</span>
          {version.rolled_back_from && <small className="muted">copy of v{version.rolled_back_from}</small>}
        </th>
        <td>
          {version.uploaded_by_role ?? "unknown role"}
          <small className="muted">{formatDateTime(version.created_at)}</small>
        </td>
        <td>
          {formatBytes(version.size_bytes)}
          {version.page_count ? <small className="muted">{version.page_count} pages</small> : null}
        </td>
        <td>
          {/* The file's fingerprint: two versions with different content have different ones, which is how a re-upload under the same name is told apart. */}
          <code className="version-hash" title={`SHA-256 ${version.content_sha256}`}>{version.content_sha256.slice(0, 8)}</code>
        </td>
        <td>
          {version.chunk_count}
          <small className="muted">{version.chunks_reused} reused · {version.chunks_embedded} new</small>
          {/* How it was cut, so two versions with the same content fingerprint (a re-split) are told apart. */}
          <small className="muted version-split">{splitLabel(version.chunk_size, version.chunk_overlap)}</small>
        </td>
        <td className="version-actions">
          {version.original_stored ? (
            <a
              className="button button--ghost"
              href={`/backend${base(documentId)}/versions/${version.version}/file`}
              download
              aria-label={`Download the original of version ${version.version}`}
            >
              <Download size={15} aria-hidden="true" /> Original
            </a>
          ) : (
            // Said outright, so a missing button is never a question: this version's file was not kept (it was indexed before
            // originals were stored, or the document storage was off), though its passages are still searched and compared.
            <small className="muted version-no-original">Original not kept</small>
          )}
          {isDraft && canPublish && (
            <Button variant="secondary" onClick={() => onAsk("publish")} disabled={busy}>
              Publish
            </Button>
          )}
          {canRollBack && (
            <Button variant="secondary" onClick={() => onAsk("rollback")} disabled={busy}>
              Roll back to this
            </Button>
          )}
          {isDraft && canUpdate && (
            <Button variant="ghost" onClick={() => onAsk("discard")} disabled={busy}>
              Discard
            </Button>
          )}
        </td>
      </tr>
      {pending && confirmation && (
        <tr className="confirm-row">
          <td colSpan={6}>
            <div className="confirm-bar" role="alertdialog" aria-label={`Confirm ${pending} of version ${version.version}`}>
              <span>{confirmation.question}</span>
              <span className="confirm-bar__buttons">
                <Button variant="ghost" onClick={onCancel} disabled={busy}>
                  Cancel
                </Button>
                <Button onClick={() => onConfirm(pending)} disabled={busy} icon={busy ? <LoaderCircle className="spin" size={16} /> : undefined}>
                  {confirmation.confirm}
                </Button>
              </span>
            </div>
          </td>
        </tr>
      )}
    </Fragment>
  );
}

function ComparePanel({ documentId, versions }: { documentId: string; versions: DocumentVersion[] }) {
  const [to, setTo] = useState(versions[0].version);
  const [from, setFrom] = useState(versions[1].version);
  const [diff, setDiff] = useState<VersionDiff | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function compare() {
    setLoading(true);
    setError(null);
    try {
      setDiff(await apiRequest<VersionDiff>(`${base(documentId)}/versions/${from}/diff/${to}`));
    } catch (caught) {
      setDiff(null);
      setError(caught instanceof Error ? caught.message : "The versions could not be compared.");
    } finally {
      setLoading(false);
    }
  }

  const options = versions.map((item) => (
    <option key={item.version} value={item.version}>
      Version {item.version} ({STATE_LABEL[item.state]})
    </option>
  ));
  return (
    <section className="version-card" aria-label="Compare versions">
      <div className="section-heading">
        <div>
          <h2>Compare versions</h2>
          <p>See which passages were removed and added</p>
        </div>
      </div>
      <div className="compare-controls">
        <label className="field">
          <span>From</span>
          <select value={from} onChange={(event) => setFrom(Number(event.target.value))}>
            {options}
          </select>
        </label>
        <label className="field">
          <span>To</span>
          <select value={to} onChange={(event) => setTo(Number(event.target.value))}>
            {options}
          </select>
        </label>
        <Button onClick={() => void compare()} disabled={loading || from === to} icon={loading ? <LoaderCircle className="spin" size={16} /> : <GitCompare size={16} />}>
          Compare
        </Button>
      </div>
      {error && <Notice tone="error">{error}</Notice>}
      {diff && <DiffView diff={diff} />}
    </section>
  );
}

function DiffView({ diff }: { diff: VersionDiff }) {
  return (
    <div className="diff">
      <p className="diff__summary" role="status">
        Version {diff.from_version} to version {diff.to_version}: {diff.removed.length} removed, {diff.added.length} added,{" "}
        {diff.unchanged} unchanged.
      </p>
      <div className="diff__columns">
        <DiffColumn title="Removed" tone="removed" chunks={diff.removed} />
        <DiffColumn title="Added" tone="added" chunks={diff.added} />
      </div>
    </div>
  );
}

const DIFF_PAGE = 20;

function DiffColumn({ title, tone, chunks }: { title: string; tone: "removed" | "added"; chunks: DiffChunk[] }) {
  const [shown, setShown] = useState(DIFF_PAGE);
  return (
    <div className={`diff__column diff__column--${tone}`}>
      <h3>
        {title} ({chunks.length})
      </h3>
      {chunks.length === 0 && <p className="muted">Nothing {tone}.</p>}
      <ul>
        {chunks.slice(0, shown).map((chunk) => (
          <li key={chunk.chunk_sha256}>
            <small>{chunk.page_number ? `Page ${chunk.page_number}` : `Passage ${chunk.chunk_index + 1}`}</small>
            <p>{chunk.text}</p>
          </li>
        ))}
      </ul>
      {chunks.length > shown && (
        <Button variant="ghost" onClick={() => setShown((count) => count + DIFF_PAGE)}>
          Show {Math.min(DIFF_PAGE, chunks.length - shown)} more
        </Button>
      )}
    </div>
  );
}
