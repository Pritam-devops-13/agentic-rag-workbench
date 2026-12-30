"use client";

import { Download, Lightbulb, RefreshCw } from "lucide-react";
import { useId, useMemo, useState } from "react";

import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { PageHeading } from "@/components/ui/page-heading";
import { SlidingSegmented } from "@/components/ui/sliding-segmented";
import { Skeleton } from "@/components/ui/skeleton";
import { BudgetPanel } from "@/features/analytics/budget-panel";
import { ShareDonut } from "@/features/analytics/share-donut";
import { UsageBreakdown, type BreakdownRow } from "@/features/analytics/usage-breakdown";
import { TokenChart } from "@/features/analytics/usage-chart";
import { downloadCsv } from "@/features/analytics/usage-export";
import { useOrgUsage, useUsageNames } from "@/hooks/use-org-usage";
import { useWorkspaceUser } from "@/hooks/use-workspace-user";
import { usageLabel } from "@/lib/model-labels";
import {
  formatDay,
  formatSpan,
  formatTokens,
  isQuiet,
  NO_WORKSPACE_NOTE,
  PERIODS,
  peopleIn,
  personLabel,
  workspaceLabel,
  type Names,
  type OrgUsage,
  type UsagePeriod
} from "@/lib/org-usage";
import { csvFilename, formatBig, lastActiveDay, observations, percentOf, tokensPerCall, usageCsv } from "@/lib/usage-view";

/** Analytics (administrators only): how many tokens the organization used, by workspace, by person and by model. Counts only:
 *  nothing of what was asked or answered, and no money. Who may open it is the API's decision (the menu only reflects it). */
export default function AnalyticsPage() {
  const user = useWorkspaceUser();
  if (user.features?.usage_admin !== true) {
    return <div className="empty-state empty-state--small" role="alert"><h3>Only administrators can see analytics</h3><p>Administrators can see how many tokens the organization used. Your own chats are in Chat.</p></div>;
  }
  return <Analytics budget={user.features?.budget_admin === true} />;
}

type Tab = "usage" | "budget";

function Analytics({ budget }: { budget: boolean }) {
  const tabs = useId();
  const [tab, setTab] = useState<Tab>("usage");
  const [period, setPeriod] = useState<UsagePeriod>("month");
  const [exported, setExported] = useState<string | null>(null);
  const { usage, loading, error, refresh } = useOrgUsage(period);
  const { names, complete } = useUsageNames();

  function choosePeriod(next: UsagePeriod) {
    setExported(null);
    setPeriod(next);
  }

  /** The figures on screen, as a file: the same names the screen shows (a model by its provider's id, a person by name). */
  function exportCsv() {
    if (!usage) return;
    const models = new Map(usage.by_model.map((item) => [item.model, usageLabel(item)]));
    const filename = csvFilename(usage);
    downloadCsv(filename, usageCsv(usage, {
      model: (model) => models.get(model) ?? model,
      workspace: (projectId) => workspaceLabel(projectId, names),
      person: (userId) => ({ name: personLabel(userId, names), detail: names.people.get(userId)?.email ?? "" })
    }));
    setExported(filename);
  }

  return (
    <div className="page-stack analytics-page">
      <PageHeading
        title="Analytics"
        description={tab === "budget" ? "Your organization's monthly budget, and how you split it among workspaces." : "How many tokens your organization used, by workspace, by person and by model. Counts only: never what was asked or answered."}
        actions={tab === "budget" ? undefined :
          <>
            <SlidingSegmented label="Period" options={PERIODS} value={period} onChange={choosePeriod} />
            <Button variant="secondary" onClick={exportCsv} disabled={!usage || isQuiet(usage)} icon={<Download size={16} />}>Export CSV</Button>
            <Button variant="secondary" onClick={() => void refresh()} disabled={loading} icon={<RefreshCw size={16} className={loading ? "spin" : undefined} />}>Refresh</Button>
          </>
        }
      />
      {budget && (
        <div className="saved-tabs"><div className="saved-tabs__list" role="tablist" aria-label="Analytics views">
          <button role="tab" id={`${tabs}-usage`} aria-selected={tab === "usage"} aria-controls={`${tabs}-panel`} className={tab === "usage" ? "is-active" : ""} onClick={() => setTab("usage")}>Usage</button>
          <button role="tab" id={`${tabs}-budget`} aria-selected={tab === "budget"} aria-controls={`${tabs}-panel`} className={tab === "budget" ? "is-active" : ""} onClick={() => setTab("budget")}>Budget</button>
        </div></div>
      )}
      <div role={budget ? "tabpanel" : undefined} id={`${tabs}-panel`} aria-labelledby={budget ? `${tabs}-${tab}` : undefined} className="page-stack">
        {tab === "budget" ? <BudgetPanel /> : (
          <>
            {error && <Notice tone="error">{error}</Notice>}
            {!complete && <Notice tone="error">Some names could not be loaded, so a few people or workspaces are shown by a short id.</Notice>}
            {exported && <p className="analytics-status" role="status">Downloaded {exported}</p>}
            {!usage && loading && <Loading />}
            {usage && (
              <>
                {/* The figures stay at full strength while new ones load; a thin moving line says that they are being replaced. */}
                {loading && <div className="analytics-updating" role="status"><span className="sr-only">Updating…</span></div>}
                <Report usage={usage} names={names} />
              </>
            )}
          </>
        )}
      </div>
    </div>
  );
}

function Loading() {
  return <div className="analytics-loading" aria-busy="true" aria-label="Loading usage"><Skeleton className="skeleton--block" /><Skeleton className="skeleton--block" /><Skeleton className="skeleton--block" /></div>;
}

/** One figure on the strip at the top: what it is, how much, and what that means (its share of the whole, or its size per call). */
function Kpi({ label, value, context }: { label: string; value: number; context: string }) {
  // From ten million the figure is written short ("12.3M") so that it fits its card; the whole number is on hover.
  const short = value >= 10_000_000;
  return <div className="kpi"><span className="kpi__label">{label}</span><strong className="kpi__value" title={short ? formatTokens(value) : undefined}>{short ? formatBig(value) : formatTokens(value)}</strong><small className="kpi__context">{context}</small></div>;
}

function Report({ usage, names }: { usage: OrgUsage; names: Names }) {
  const { totals } = usage;
  const modelNames = useMemo(() => new Map(usage.by_model.map((item) => [item.model, usageLabel(item)])), [usage.by_model]);
  const notes = useMemo(() => observations(usage, (model) => modelNames.get(model) ?? model, (userId) => personLabel(userId, names)), [usage, modelNames, names]);

  if (isQuiet(usage)) {
    return <div className="empty-state empty-state--small"><h3>No usage in this period</h3><p>Nothing was asked of a model between {formatDay(usage.first)} and {formatDay(usage.last)}. Try a longer period.</p></div>;
  }

  const last = lastActiveDay(usage.by_day);
  const perCall = tokensPerCall(totals);
  const models: BreakdownRow[] = usage.by_model.map((item) => ({ key: item.model, label: usageLabel(item), usage: item }));
  const workspaces: BreakdownRow[] = usage.by_workspace.map((item) => ({
    key: item.project_id ?? "none",
    label: workspaceLabel(item.project_id, names),
    note: item.project_id === null ? NO_WORKSPACE_NOTE : undefined,
    usage: item,
    children: peopleIn(usage, item.project_id).map((person) => ({ key: person.user_id, label: personLabel(person.user_id, names), usage: person }))
  }));
  const people: BreakdownRow[] = usage.by_user.map((item) => ({ key: item.user_id, label: personLabel(item.user_id, names), note: names.people.get(item.user_id)?.name ? names.people.get(item.user_id)?.email : undefined, usage: item }));

  return (
    <div className="analytics-report">
      <p className="analytics-status">{formatSpan(usage.first, usage.last)} · {formatTokens(totals.calls)} model {totals.calls === 1 ? "call" : "calls"}{last ? ` · last use ${formatDay(last)}` : ""}</p>
      <section className="analytics-stats" aria-label="Totals">
        <Kpi label="Total tokens" value={totals.total_tokens} context="Sent plus written" />
        <Kpi label="Sent to models" value={totals.input_tokens} context={`${percentOf(totals.input_tokens, totals.total_tokens)} of all tokens · input`} />
        <Kpi label="Written by models" value={totals.output_tokens} context={`${percentOf(totals.output_tokens, totals.total_tokens)} of all tokens · output`} />
        <Kpi label="Model calls" value={totals.calls} context={`${perCall === null ? "No" : formatTokens(perCall)} tokens per call`} />
      </section>
      {notes.length > 0 && (
        <aside className="usage-note" aria-label="Worth noting">
          <Lightbulb size={18} aria-hidden="true" />
          <ul>{notes.map((note) => <li key={note}>{note}</li>)}</ul>
        </aside>
      )}
      {/* A ring of one slice says nothing the table below does not: it is drawn only when there are models to compare. */}
      <div className={`usage-charts${usage.by_model.length >= 2 ? "" : " usage-charts--single"}`}>
        <TokenChart days={usage.by_day} />
        {usage.by_model.length >= 2 && (
          <div className="usage-card">
            <ShareDonut title="Tokens by model" items={usage.by_model.map((item) => ({ label: usageLabel(item), value: item.total_tokens }))} format={formatTokens} total={formatTokens(totals.total_tokens)} note="Shares of tokens, not of cost." />
          </div>
        )}
      </div>
      <UsageBreakdown
        views={[
          { key: "model", tab: "By model", first: "Model", noun: "models", singular: "model", caption: "Tokens by model", rows: models, whole: totals.total_tokens },
          { key: "workspace", tab: "By workspace", first: "Workspace", noun: "workspaces", singular: "workspace", caption: "Tokens by workspace, each with the people who used it", rows: workspaces, whole: totals.total_tokens, childNoun: "people" },
          { key: "person", tab: "By person", first: "Person", noun: "people", singular: "person", caption: "Tokens by person", rows: people, whole: totals.total_tokens }
        ]}
      />
      <p className="analytics-note">
        Tokens are as the model providers reported them. Days are UTC. A model call is one request to a model; an agent run makes several.
        {totals.estimated_tokens > 0 && ` ${formatTokens(totals.estimated_tokens)} tokens are estimates, because the provider gave no count.`}
      </p>
    </div>
  );
}
