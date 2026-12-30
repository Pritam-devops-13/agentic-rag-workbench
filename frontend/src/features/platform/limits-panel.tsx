"use client";

import { Box, Save, Wallet } from "lucide-react";
import { useId, useMemo, useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { Skeleton } from "@/components/ui/skeleton";
import { labeller, labelsFrom } from "@/lib/model-labels";
import { ModelAccessList } from "@/features/platform/model-access-list";
import { useOrganizationLimits } from "@/hooks/use-limits";
import { formatUsd } from "@/lib/platform-usage";
import {
  changedBy,
  describeChange,
  NO_WORKSPACE_SHARE,
  NO_WORKSPACE_SHARE_NOTE,
  parseAmount,
  parseWhole,
  shareLabel,
  STATE_LABEL,
  type AuditLine,
  type BudgetState,
  type LimitsBody,
  type SupervisorLimits
} from "@/lib/limits";

export function StateBadge({ state }: { state: BudgetState }) {
  return <span className={`budget-badge budget-badge--${state}`}>{STATE_LABEL[state]}</span>;
}

/** The supervisor sets an organization's limits here: a monthly budget (hard refuses at 100%, soft only flags), tokens per
 *  minute, and the models it may use. What the organization's administrator split off for workspaces is shown, and is theirs. */
export function LimitsPanel({ tenantId, title = "Limits" }: { tenantId: string; title?: string }) {
  const state = useOrganizationLimits(tenantId);
  return (
    <section className="analytics-section" aria-labelledby="limits-title">
      <h2 id="limits-title">{title}</h2>
      <LimitsView state={state} withChanges />
    </section>
  );
}

export type LimitsState = ReturnType<typeof useOrganizationLimits>;

/** The limits of one organization, driven by a state the caller owns (so a page can show the same numbers in its summary). */
export function LimitsView({ state, withChanges = false }: { state: LimitsState; withChanges?: boolean }) {
  const { data, loading, error, saving, saveLimits } = state;
  // Kept here, not in the form: a saved change gives the form a new key (it starts again from what was saved), which would
  // take its message with it.
  const [notice, setNotice] = useState<{ tone: "success" | "error"; text: string } | null>(null);

  async function save(body: LimitsBody) {
    setNotice(null);
    const result = await saveLimits(body);
    setNotice(result.ok ? { tone: "success", text: "Limits saved. They apply to new requests at once." } : { tone: "error", text: result.message });
    return result;
  }

  return (
    <>
      {error && <Notice tone="error">{error}</Notice>}
      {notice && <Notice tone={notice.tone}>{notice.text}</Notice>}
      {!data && loading && <Skeleton className="skeleton--block" />}
      {data && <LimitsForm key={data.updated_at ?? "unset"} data={data} saving={saving} onSave={save} withChanges={withChanges} />}
    </>
  );
}

function LimitsForm({ data, saving, onSave, withChanges }: { data: SupervisorLimits; saving: boolean; onSave: (body: LimitsBody) => Promise<{ ok: true } | { ok: false; message: string }>; withChanges: boolean }) {
  const id = useId();
  const [unlimitedBudget, setUnlimitedBudget] = useState(data.limits.monthly_budget_usd === null);
  const [budget, setBudget] = useState(data.limits.monthly_budget_usd === null ? "" : String(data.limits.monthly_budget_usd));
  const [mode, setMode] = useState(data.limits.budget_mode);
  const [unlimitedRate, setUnlimitedRate] = useState(data.limits.tokens_per_minute === null);
  const [rate, setRate] = useState(data.limits.tokens_per_minute === null ? "" : String(data.limits.tokens_per_minute));
  // null means "follow the platform default", not "every model": the default may itself be a short list.
  const [ownList, setOwnList] = useState(data.limits.allowed_models !== null);
  const [chosen, setChosen] = useState<Set<string>>(new Set(data.limits.allowed_models ?? data.platform_default_models ?? data.available_models));
  // What an organization that follows the default gets: the default list, else every model the platform offers.
  const defaultSet = new Set(data.platform_default_models ?? data.available_models);

  const parsedBudget = unlimitedBudget ? null : parseAmount(budget);
  const parsedRate = unlimitedRate ? null : parseWhole(rate);
  const problem =
    !unlimitedBudget && budget.trim() === "" ? "Enter a monthly budget, or tick No budget (unlimited)."
      : parsedBudget === undefined ? "The monthly budget must be a number of dollars, or tick No budget (unlimited)."
        : !unlimitedRate && rate.trim() === "" ? "Enter tokens per minute, or tick No limit."
          : parsedRate === undefined ? "Tokens per minute must be a whole number, or tick No limit."
            : ownList && chosen.size === 0 ? "Choose at least one model, or follow the platform default."
              : null;

  const toggle = (model: string) => setChosen((current) => { const next = new Set(current); if (next.has(model)) next.delete(model); else next.add(model); return next; });

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (problem || parsedBudget === undefined || parsedRate === undefined) return;
    await onSave({
      monthly_budget_usd: parsedBudget,
      budget_mode: mode,
      tokens_per_minute: parsedRate,
      allowed_models: ownList ? data.available_models.filter((model) => chosen.has(model)) : null
    });
  }

  const { status } = data;
  return (
    <div className="limits-grid">
      {(data.over_allocated || (data.limits.budget_mode === "soft" && status.state === "over")) && (
        <div className="limits-status" aria-label="Where this organization stands">
          {data.limits.budget_mode === "soft" && status.state === "over" && <p className="muted">A soft budget does not refuse anything: this is only a flag.</p>}
          {data.over_allocated && <Notice tone="error">{`The organization's administrator split ${formatUsd(data.allocated_usd)} among workspaces, more than this budget. The budget applies now; they will need to split it again.`}</Notice>}
        </div>
      )}
      {withChanges && (
        <div className="limits-status" aria-label="Where this organization stands">
          {data.limits.monthly_budget_usd === null
            ? <p className="muted">No monthly budget is set, so nothing is refused for cost.</p>
            : <p><strong>{formatUsd(status.spent_usd)}</strong> of {formatUsd(data.limits.monthly_budget_usd)} used this month{status.percent !== null ? ` (${status.percent}%)` : ""} <StateBadge state={status.state} /></p>}
        </div>
      )}

      <form className="limits-form" onSubmit={(event) => void submit(event)} aria-label="Limits for this organization">
        <div className="limits-cols">
          <section className="org-card" aria-labelledby={`${id}-budget-title`}>
            <header className="org-card__head"><span className="org-card__icon" aria-hidden="true"><Wallet size={18} /></span><div><h3 id={`${id}-budget-title`}>Monthly budget &amp; limits</h3><p className="muted">Control spend and usage for this organization.</p></div></header>
            <div className="field">
              <label htmlFor={`${id}-budget`}>Monthly budget (USD)</label>
              <div className="limits-money"><span aria-hidden="true">$</span><input id={`${id}-budget`} data-org-focus="budget" inputMode="decimal" value={budget} onChange={(event) => setBudget(event.target.value)} placeholder={unlimitedBudget ? "Unlimited" : "1,000"} disabled={saving || unlimitedBudget} /></div>
              <label className="limits-check"><input type="checkbox" data-org-focus="budget-off" checked={unlimitedBudget} onChange={(event) => setUnlimitedBudget(event.target.checked)} disabled={saving} /> No budget (unlimited)</label>
            </div>
            <fieldset className="limits-mode" disabled={saving || unlimitedBudget} data-org-section="mode">
              <legend>Usage limit behavior</legend>
              <div className="limits-modes">
                <label className={`limits-pick${mode === "hard" ? " is-on" : ""}`}><input type="radio" data-org-focus="mode" name={`${id}-mode`} checked={mode === "hard"} onChange={() => setMode("hard")} /> <span>Hard limit <small>Stop new requests when the budget is reached.</small></span></label>
                <label className={`limits-pick${mode === "soft" ? " is-on" : ""}`}><input type="radio" data-org-focus="mode" name={`${id}-mode`} checked={mode === "soft"} onChange={() => setMode("soft")} /> <span>Soft limit <small>Only flag usage here; nothing is refused.</small></span></label>
              </div>
            </fieldset>
            <div className="field">
              <label htmlFor={`${id}-rate`}>Tokens per minute</label>
              <input id={`${id}-rate`} inputMode="numeric" value={rate} onChange={(event) => setRate(event.target.value)} placeholder={unlimitedRate ? "Unlimited" : "100,000"} disabled={saving || unlimitedRate} />
              <label className="limits-check"><input type="checkbox" checked={unlimitedRate} onChange={(event) => setUnlimitedRate(event.target.checked)} disabled={saving} /> No limit</label>
            </div>
          </section>

          <section className="org-card" aria-labelledby={`${id}-models-title`}>
            <header className="org-card__head"><span className="org-card__icon" aria-hidden="true"><Box size={18} /></span><div><h3 id={`${id}-models-title`}>Model access</h3><p className="muted">Choose which models this organization can use. A request for any other is refused.</p></div></header>
            <fieldset className="limits-models" disabled={saving}>
              <legend className="sr-only">Models this organization may use</legend>
              <div className="limits-picks">
                <label className={`limits-pick${!ownList ? " is-on" : ""}`}><input type="radio" data-org-focus="models" name={`${id}-models`} checked={!ownList} onChange={() => setOwnList(false)} /> <span>Follow the platform default <small>Use the models available to all organizations.</small></span></label>
                <label className={`limits-pick${ownList ? " is-on" : ""}`}><input type="radio" data-org-focus="models" name={`${id}-models`} checked={ownList} onChange={() => setOwnList(true)} /> <span>Select specific models <small>Allow only the models you choose.</small></span></label>
              </div>
              <ModelAccessList
                available={data.available_models}
                details={data.models}
                isOn={(model) => (ownList ? chosen.has(model) : defaultSet.has(model))}
                readOnly={!ownList}
                onToggle={toggle}
                onSetAll={(on) => setChosen(on ? new Set(data.available_models) : new Set())}
                status={(_, on) => (ownList ? null : on ? "In the platform default" : "Not in the platform default")}
              />
            </fieldset>
          </section>
        </div>
        {problem && <p className="chat-error" role="alert">{problem}</p>}
        <div className="workflow-form__footer"><span>Every change is recorded below with your id.</span><Button type="submit" disabled={saving || problem !== null} icon={<Save size={16} />}>{saving ? "Saving…" : "Save limits"}</Button></div>
      </form>

      <Shares data={data} />
      {withChanges && <Audit lines={data.audit} workspaces={workspaceNames(data)} labelOf={labeller(labelsFrom(data.models))} />}
    </div>
  );
}

/** Workspace id -> name, for naming the workspace a share change was about. */
export const workspaceNames = (data: SupervisorLimits): Map<string, string> => new Map(data.shares.filter((line) => line.project_id !== null && line.name !== null).map((line) => [line.project_id as string, line.name as string]));

function Shares({ data }: { data: SupervisorLimits }) {
  const shared = data.shares.filter((line) => line.share_usd !== null);
  if (data.limits.monthly_budget_usd === null && shared.length === 0) return null;
  return (
    <div className="limits-block">
      <h3>Shares set by the organization&apos;s administrator</h3>
      {shared.length === 0
        ? <p className="muted">Nothing is split yet: every workspace is held only by the organization&apos;s budget.</p>
        : <table className="usage-table">
            <caption className="sr-only">Workspace shares of the monthly budget</caption>
            <thead><tr><th scope="col">Workspace</th><th scope="col" className="num">Share</th><th scope="col" className="num">Spent this month</th><th scope="col" className="num">Status</th></tr></thead>
            <tbody>
              {shared.map((line) => (
                <tr key={line.project_id ?? "none"} className="usage-row">
                  <th scope="row">{shareLabel(line)}{line.project_id === null && <small>{NO_WORKSPACE_SHARE_NOTE}</small>}</th>
                  <td className="num">{formatUsd(line.share_usd ?? 0)}</td>
                  <td className="num">{formatUsd(line.spent_usd)}</td>
                  <td className="num"><StateBadge state={line.state} /></td>
                </tr>
              ))}
            </tbody>
          </table>}
      <p className="analytics-note">Allocated {formatUsd(data.allocated_usd)}{data.limits.monthly_budget_usd !== null ? ` of ${formatUsd(data.limits.monthly_budget_usd)}` : ""}. A share caps a workspace; it does not reserve money for it.</p>
    </div>
  );
}

/** The recent changes, newest first, who made them and in which role. ``workspaces`` names the workspace a share change was about. */
export function Audit({ lines, workspaces, labelOf }: { lines: AuditLine[]; workspaces: Map<string, string>; labelOf?: (name: string) => string }) {
  const when = useMemo(() => new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" }), []);
  if (lines.length === 0) return <div className="limits-block"><h3>Changes</h3><p className="muted">Nothing has been changed yet.</p></div>;
  return (
    <div className="limits-block">
      <h3>Changes</h3>
      <ol className="audit-list" aria-label="Changes to the limits">
        {lines.map((line) => (
          <li key={line.id}>
            <span className="audit-list__what">{line.about === "workspace" ? `${line.workspace_id === null ? NO_WORKSPACE_SHARE : workspaces.get(line.workspace_id) ?? "A deleted workspace"} ` : ""}{describeChange(line, labelOf)}</span>
            <small>{line.actor_role === "supervisor" ? "Platform supervisor" : "Administrator"} {line.actor_id} · {when.format(new Date(line.at))} UTC</small>
          </li>
        ))}
      </ol>
    </div>
  );
}


const changeTime = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" });

/** Changes to an organization's limits as a table: when, who (role and id), and what. ``limit`` shows only the newest few. */
export function ChangesTable({ lines, workspaces, limit, labelOf }: { lines: AuditLine[]; workspaces: Map<string, string>; limit?: number; labelOf?: (name: string) => string }) {
  const shown = limit === undefined ? lines : lines.slice(0, limit);
  if (shown.length === 0) return <p className="muted">Nothing has been changed yet.</p>;
  return (
    <div className="org-table-wrap">
      <table className="usage-table">
        <caption className="sr-only">Changes to this organization&apos;s limits and models, newest first</caption>
        <thead><tr><th scope="col">Time (UTC)</th><th scope="col">Changed by</th><th scope="col">Change</th></tr></thead>
        <tbody>
          {shown.map((line) => (
            <tr key={line.id} className="usage-row">
              <td>{changeTime.format(new Date(line.at))}</td>
              <td>{changedBy(line).primary}<small className="usage-sub">{changedBy(line).secondary}</small></td>
              <td>{line.about === "workspace" ? `${line.workspace_id === null ? NO_WORKSPACE_SHARE : workspaces.get(line.workspace_id) ?? "A deleted workspace"} ` : ""}{describeChange(line, labelOf)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
