"use client";

import { ArrowLeft, CircleCheck, Minus, Plus, Save, SlidersHorizontal, Users } from "lucide-react";
import Link from "next/link";
import { useId, useMemo, useState } from "react";

import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { Skeleton } from "@/components/ui/skeleton";
import { ModelAccessList } from "@/features/platform/model-access-list";
import { usePlatformDefaults } from "@/hooks/use-limits";
import { useOrganizations } from "@/hooks/use-organizations";
import { useWorkspaceUser } from "@/hooks/use-workspace-user";
import { changedBy, describeDefaultsChange, type AuditLine, type PlatformDefaults } from "@/lib/limits";
import { labeller, labelsFrom } from "@/lib/model-labels";

const when = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" });

/** The models every organization gets unless the supervisor gave it a list of its own (platform supervisor only): so a model added
 *  to the platform is not open to a new customer until it is ticked here, or in that organization's own list. */
export default function DefaultModelsPage() {
  const user = useWorkspaceUser();
  if (user.platform == null) {
    return <div className="empty-state empty-state--small" role="alert"><h3>Only the platform supervisor can set the default models</h3><p>An organization&apos;s administrators see which models they may use in Analytics.</p></div>;
  }
  return <Page />;
}

function Page() {
  const { data, loading, error, saving, saveDefaults } = usePlatformDefaults();
  const organizations = useOrganizations();
  // Kept here, not in the form: a saved change gives the form a new key, which would take its message with it.
  const [notice, setNotice] = useState<{ tone: "success" | "error"; text: string } | null>(null);

  // How many organizations follow the default: the ones that would lose a model the moment it is taken off.
  const followers = organizations.data ? organizations.data.filter((item) => item.models_from === "default" || item.models_from === "all").length : null;

  async function save(models: string[] | null) {
    setNotice(null);
    const result = await saveDefaults(models);
    setNotice(result.ok ? { tone: "success", text: "Saved. Organizations that follow the default get the change at once." } : { tone: "error", text: result.message });
    return result;
  }

  return (
    <div className="page-stack analytics-page org-page org-defaults">
      <nav aria-label="Breadcrumb" className="org-crumbs"><Link href="/app/organizations">Organizations</Link><span aria-hidden="true"> / </span><span>Default models</span></nav>
      <header className="page-heading">
        <div><h1>Default model access</h1><p>Choose which models organizations can use by default.</p></div>
        <div className="page-actions"><Link className="button button--secondary" href="/app/organizations"><ArrowLeft size={16} aria-hidden="true" /> Back to organizations</Link></div>
      </header>
      {error && <Notice tone="error">{error}</Notice>}
      {notice && <Notice tone={notice.tone}>{notice.text}</Notice>}
      {!data && loading && <Skeleton className="skeleton--block" />}
      {data && (
        <>
          <div className="org-banner">
            <span><Users size={18} aria-hidden="true" /> Applies to organizations without a custom model list, including new organizations.</span>
            <strong className="org-banner__pill">{data.organizations_with_own_list} {data.organizations_with_own_list === 1 ? "organization has" : "organizations have"} their own list</strong>
          </div>
          <Form key={JSON.stringify(data.default_models)} data={data} saving={saving} followers={followers} onSave={save} />
          <Recent lines={data.audit} labelOf={labeller(labelsFrom(data.models))} />
        </>
      )}
    </div>
  );
}

const sameSet = (a: Set<string>, b: string[]) => a.size === b.length && b.every((item) => a.has(item));

function Form({ data, saving, followers, onSave }: { data: PlatformDefaults; saving: boolean; followers: number | null; onSave: (models: string[] | null) => Promise<{ ok: true } | { ok: false; message: string }> }) {
  const id = useId();
  const saved = data.default_models;
  const [every, setEvery] = useState(saved === null);
  const [chosen, setChosen] = useState<Set<string>>(new Set(saved ?? data.available_models));

  const dirty = every !== (saved === null) || (!every && saved !== null && !sameSet(chosen, saved));
  const problem = !every && chosen.size === 0 ? "Choose at least one model, or switch to All models." : null;

  // Models that organizations following the default have now and would not after saving.
  const nowAllowed = saved ?? data.available_models;
  const after = every ? data.available_models : data.available_models.filter((model) => chosen.has(model));
  const removed = useMemo(() => nowAllowed.filter((model) => !after.includes(model)), [nowAllowed, after]);

  const toggle = (model: string) => setChosen((current) => { const next = new Set(current); if (next.has(model)) next.delete(model); else next.add(model); return next; });
  const discard = () => { setEvery(saved === null); setChosen(new Set(saved ?? data.available_models)); };

  async function submit() {
    if (problem || !dirty) return;
    await onSave(every ? null : after);
  }

  return (
    <form className="org-card" aria-labelledby={`${id}-policy`} onSubmit={(event) => { event.preventDefault(); void submit(); }}>
      <div><h2 id={`${id}-policy`}>Access policy</h2><p className="muted">Choose how default access is managed.</p></div>
      <fieldset className="limits-models" disabled={saving}>
        <legend className="sr-only">Default access policy</legend>
        <div className="limits-modes">
          <label className={`limits-pick${every ? " is-on" : ""}`}><input type="radio" name={`${id}-policy`} checked={every} onChange={() => setEvery(true)} /> <span>All models <small>Includes every current and future model.</small></span></label>
          <label className={`limits-pick${!every ? " is-on" : ""}`}><input type="radio" name={`${id}-policy`} checked={!every} onChange={() => setEvery(false)} /> <span>Selected models <small>Only models you select below are available.</small></span></label>
        </div>
      </fieldset>
      {every
        ? <p className="inv-warn" role="note">A model added to the platform later is open to every organization without its own list at once.</p>
        : <p className="analytics-note">New models stay unavailable until you select them.</p>}

      <div className="org-defaults__models">
        <h3>Available models <span className="org-count">{every ? "all" : `${after.length} selected`}</span></h3>
        <fieldset disabled={saving || every} className="org-defaults__fieldset">
          <legend className="sr-only">Available models</legend>
          <ModelAccessList available={data.available_models} details={data.models} isOn={(model) => (every ? true : chosen.has(model))} readOnly={every} onToggle={toggle} onSetAll={(on) => setChosen(on ? new Set(data.available_models) : new Set())} />
        </fieldset>
      </div>

      {removed.length > 0 && (
        <p className="inv-warn" role="note">
          Saving takes {removed.join(", ")} away from {followers === null ? "every organization that follows the default" : `${followers} ${followers === 1 ? "organization that follows" : "organizations that follow"} the default`}, at once. Requests for {removed.length === 1 ? "it" : "them"} are then refused.
        </p>
      )}
      {problem && <p className="chat-error" role="alert">{problem}</p>}

      <div className="org-defaults__footer">
        <span className="org-defaults__status">{saving ? "Saving…" : problem ? "" : dirty ? "Unsaved changes" : <><CircleCheck size={16} aria-hidden="true" /> All changes saved</>}</span>
        <Button type="button" variant="secondary" disabled={!dirty || saving} onClick={discard}>Discard</Button>
        <Button type="submit" disabled={!dirty || saving || problem !== null} icon={<Save size={16} />}>{saving ? "Saving…" : "Save changes"}</Button>
      </div>
    </form>
  );
}

function Recent({ lines, labelOf }: { lines: AuditLine[]; labelOf: (name: string) => string }) {
  const id = useId();
  return (
    <section className="org-card" aria-labelledby={`${id}-recent`}>
      <div><h2 id={`${id}-recent`}>Recent changes</h2><p className="muted">Every change to the default models, with who made it. Changes are recorded in the audit log.</p></div>
      {lines.length === 0
        ? <p className="muted">Nothing has been changed yet.</p>
        : (
          <ol className="org-changes" aria-label="Changes to the default models">
            {lines.map((line) => {
              const change = describeDefaultsChange(line, labelOf);
              return (
                <li key={line.id}>
                  <span className={`org-changes__icon org-changes__icon--${change.kind}`} aria-hidden="true">{change.kind === "added" ? <Plus size={16} /> : change.kind === "removed" ? <Minus size={16} /> : <SlidersHorizontal size={16} />}</span>
                  <span className="org-changes__text"><strong>{change.title}</strong><small>{changedBy(line).primary} · {changedBy(line).secondary} · {when.format(new Date(line.at))} UTC</small></span>
                  {change.kind === "to-selected" && change.added.length > 0 && <span className="org-changes__chips">{change.added.map((model) => <span key={model} className="provider-chip">+ {labelOf(model)}</span>)}</span>}
                </li>
              );
            })}
          </ol>
        )}
      {lines.length >= 25 && <p className="analytics-note">Showing the latest 25 changes.</p>}
    </section>
  );
}
