"use client";

import { Copy, Pencil, Trash2 } from "lucide-react";
import Link from "next/link";
import { useId, useState } from "react";

import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import type { PromptDetail as Detail } from "@/lib/types";

import { PromptPreview } from "./prompt-preview";
import { PromptVersions } from "./prompt-versions";
import { VersionDiff } from "./version-diff";

type Props = {
  detail: Detail;
  /** The server says this person may change templates (features.prompt_admin); the screen only reflects it. */
  canManage: boolean;
  busy: boolean;
  /** The version on show: a number, "staging" for the one waiting there, or null for the live one. */
  shown: number | "staging" | null;
  onShow: (version: number | null) => void;
  onNewVersion: () => void;
  onCustomize: () => void;
  onDelete: () => void;
  /** Open with the delete confirmation already showing (the list's trash button). */
  startConfirming?: boolean;
  onPromote: (version: number) => void;
};

/** One template: what it says, its versions, what a version changes, and (administrators) a way to preview it. */
export function PromptDetail({ detail, canManage, busy, shown, onShow, onNewVersion, onCustomize, onDelete, onPromote, startConfirming = false }: Props) {
  const confirmId = useId();
  const [confirming, setConfirming] = useState(startConfirming);
  const [typed, setTyped] = useState("");
  const manageable = canManage && detail.editable;
  const live = detail.versions.find((item) => item.production);
  const staging = detail.versions.find((item) => item.staging);
  const current = (shown === "staging" ? staging : detail.versions.find((item) => item.version === shown)) ?? live ?? (detail.override_pending ? (staging ?? detail.versions[detail.versions.length - 1]) : undefined);
  const viewing = current ?? { version: detail.version, label: detail.label, production: !detail.override_pending, staging: Boolean(detail.override_pending), description: detail.description, template: detail.template, variables: detail.variables };
  const isLive = !detail.override_pending && viewing.version === detail.version;

  return (
    <article className="agent-detail" aria-label={`Template ${detail.name}`}>
      <header className="agent-detail__head">
        <div>
          <h2>{detail.name}</h2>
          {detail.description && <p>{detail.description}</p>}
        </div>
        <span className="agent-detail__chips">
          <span className={`document-state ${detail.override_pending ? "document-state--draft" : ""}`}>{detail.override_pending ? `Override pending (${detail.label})` : `Live ${detail.label}`}</span>
          <span className={`document-state ${detail.source === "platform" ? "document-state--draft" : ""}`}>{detail.source === "platform" ? "Platform template" : "Your organization"}</span>
          {detail.gate_enabled && <span className="document-state document-state--draft">{detail.gate_dataset ? `Gated: ${detail.gate_dataset}` : "Evaluation gated"}</span>}
        </span>
      </header>

      {detail.override_pending && (
        <>
          <Notice tone="info">
            {detail.gate_dataset
              ? `Your organization's override (${detail.label}) is staged and has not replaced the live platform template yet. Pass a candidate evaluation on ${detail.gate_dataset} before promoting it.`
              : `Your organization's override (${detail.label}) is staged and has not replaced the live platform template yet. Run a passing candidate evaluation before promoting it.`}
          </Notice>
          {canManage && <p className="muted"><Link href="/app/datasets">Manage eval datasets</Link></p>}
        </>
      )}
      {!detail.override_pending && detail.gate_enabled && canManage && (
        <p className="muted">
          Promotions require a passing evaluation{detail.gate_dataset ? <> on <strong>{detail.gate_dataset}</strong></> : ""}. <Link href="/app/datasets">Manage eval datasets</Link>
        </p>
      )}

      {canManage && (
        <div className="agent-detail__actions">
          {detail.editable ? (
            <>
              <Button variant="secondary" onClick={onNewVersion} disabled={busy} icon={<Pencil size={15} />}>New version</Button>
              {confirming ? (
                <form className="agent-detail__confirm" onSubmit={(event) => { event.preventDefault(); if (typed === detail.name) { setConfirming(false); setTyped(""); onDelete(); } }}>
                  <label className="field" htmlFor={confirmId}>
                    <span>Type <strong>{detail.name}</strong> to delete it for good. Every version is erased and this cannot be undone.</span>
                    <input id={confirmId} value={typed} autoComplete="off" onChange={(event) => setTyped(event.target.value)} />
                  </label>
                  <Button type="submit" variant="danger" disabled={busy || typed !== detail.name}>Delete template</Button>
                  <Button type="button" variant="ghost" onClick={() => { setConfirming(false); setTyped(""); }}>Cancel</Button>
                </form>
              ) : (
                <Button variant="ghost" onClick={() => setConfirming(true)} disabled={busy} icon={<Trash2 size={15} />}>Delete</Button>
              )}
            </>
          ) : (
            <>
              <Button variant="secondary" onClick={onCustomize} disabled={busy} icon={<Copy size={15} />}>Customize</Button>
              <span className="muted">This is a platform template, shared by every organization. Customizing creates your organization&apos;s own copy, which replaces it for you alone. A platform template cannot be deleted; delete your own copy to go back to it.</span>
            </>
          )}
        </div>
      )}

      <section className="prompt-viewer" aria-label="Template text">
        <div className="result-heading">
          <h3>{viewing.label}{viewing.production ? " (live)" : viewing.staging ? " (staging)" : ""}</h3>
          {!isLive && <Button variant="ghost" onClick={() => onShow(null)}>Show the live version</Button>}
        </div>
        <pre className="run-payload prompt-text">{viewing.template}</pre>
        <p className="muted">
          {viewing.variables.length ? <>Variables: {viewing.variables.map((variable) => <code key={variable} className="prompt-var">{variable}</code>)}</> : "No variables."}
        </p>
        {!isLive && live && (
          <details open className="prompt-compare">
            <summary>Changes from the live version ({live.label})</summary>
            <VersionDiff from={live.template} to={viewing.template} fromLabel={live.label} toLabel={viewing.label} />
          </details>
        )}
      </section>

      <PromptVersions name={detail.name} versions={detail.versions} shown={viewing.version} canManage={manageable} busy={busy} onShow={(version) => onShow(version === detail.version ? null : version)} onPromote={onPromote} />
      {manageable && <PromptPreview key={`${detail.name}:${viewing.version}`} name={detail.name} version={viewing.version} variables={viewing.variables} />}
    </article>
  );
}
