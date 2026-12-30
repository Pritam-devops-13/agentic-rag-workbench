"use client";

import { ArrowLeft, Download, Lightbulb, RefreshCw } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { Button } from "@/components/ui/button";
import { SlidingSegmented } from "@/components/ui/sliding-segmented";
import { Notice } from "@/components/ui/notice";
import { PageHeading } from "@/components/ui/page-heading";
import { Skeleton } from "@/components/ui/skeleton";
import { Stat } from "@/features/analytics/usage-parts";
import { UsageBreakdown, type BreakdownRow, type BreakdownView } from "@/features/analytics/usage-breakdown";
import { TokenChart } from "@/features/analytics/usage-chart";
import { CostTrendChart } from "@/features/platform/cost-trend-chart";
import { hasModelShare, ModelCostShare } from "@/features/platform/model-cost-share";
import { OrganizationsUsageTable } from "@/features/platform/organizations-usage-table";
import { downloadCsv } from "@/features/analytics/usage-export";
import { viewRoutes } from "@/components/layout/app-shell";
import { usePlatformUsage, useOrganizationUsage } from "@/hooks/use-platform-usage";
import { useWorkspaceUser } from "@/hooks/use-workspace-user";
import { usageLabel } from "@/lib/model-labels";
import { formatDay, formatSpan, formatTokens, NO_WORKSPACE_NOTE, PERIODS, type OrgUsage, type UsagePeriod } from "@/lib/org-usage";
import { observations, tokensPerCall } from "@/lib/usage-view";
import {
  formatRange,
  formatUsd,
  organizationCsvFilename,
  organizationLabel,
  organizationUsageCsv,
  personName,
  platformCsvFilename,
  platformUsageCsv,
  projectionCaveat,
  workspaceName,
  type MoneyTotals,
  type MonthProjection,
  type OrganizationDetail,
  type PlatformUsage
} from "@/lib/platform-usage";

/** Usage (platform supervisor only): what every organization spent, and where this month will end. Tokens, calls and dollars:
 *  never what anyone asked or answered. Read only. Who may open it is the API's decision (the menu only reflects it). */
export default function PlatformUsagePage() {
  const user = useWorkspaceUser();
  if (user.platform == null) {
    return <div className="empty-state empty-state--small" role="alert"><h3>Only the platform supervisor can see this</h3><p>This page shows every organization&apos;s usage. An organization&apos;s own usage is under Analytics.</p></div>;
  }
  return <Usage />;
}

function Usage() {
  const [period, setPeriod] = useState<UsagePeriod>("month");
  const [selected, setSelected] = useState<{ tenantId: string; label: string } | null>(null);
  // A link from another page (/app/usage?org=<id>&name=<name>) opens that organization.
  useEffect(() => {
    const query = new URLSearchParams(window.location.search);
    const org = query.get("org");
    if (org) queueMicrotask(() => setSelected({ tenantId: org, label: query.get("name") || org }));
  }, []);
  return selected === null
    ? <Organizations period={period} onPeriod={setPeriod} onOpen={(tenantId, label) => setSelected({ tenantId, label })} />
    : <Organization tenantId={selected.tenantId} label={selected.label} period={period} onPeriod={setPeriod} onBack={() => setSelected(null)} />;
}

function PeriodControls({ period, onPeriod, loading, onRefresh, onExport }: { period: UsagePeriod; onPeriod: (period: UsagePeriod) => void; loading: boolean; onRefresh: () => void; /** Present when there is something to save: the export button is then shown, enabled. */ onExport?: () => void }) {
  return (
    <>
      <SlidingSegmented label="Period" options={PERIODS} value={period} onChange={onPeriod} />
      {onExport && <Button variant="secondary" onClick={onExport} icon={<Download size={16} />}>Export CSV</Button>}
      <Button variant="secondary" onClick={onRefresh} disabled={loading} icon={<RefreshCw size={16} className={loading ? "spin" : undefined} />}>Refresh</Button>
    </>
  );
}

const costNote = (totals: MoneyTotals): string | undefined => (totals.unpriced_calls > 0 ? `Incomplete: ${formatTokens(totals.unpriced_calls)} calls used a model with no price` : undefined);

function Loading() {
  return <div className="analytics-loading" aria-busy="true" aria-label="Loading usage"><Skeleton className="skeleton--block" /><Skeleton className="skeleton--block" /><Skeleton className="skeleton--block" /></div>;
}

/** Month-end, as a figure with its range, and the one sentence that says how it was reached. */
function ProjectionStat({ projection }: { projection: MonthProjection }) {
  const caveat = projectionCaveat(projection);
  const note = caveat ?? `${formatRange(projection.cost_usd)} · ${projection.remaining_days} days left`;
  return <Stat label="Projected month-end cost" value={formatUsd(projection.cost_usd.expected)} note={projection.cost_incomplete && !caveat ? `${note} · cost incomplete` : note} />;
}

function ProjectionNote({ projection }: { projection: MonthProjection }) {
  if (projection.basis_days === 0) return null;
  return <p className="analytics-note">Month-end is the cost so far this month plus the average of the last {projection.basis_days} full days times the {projection.remaining_days} days still to come. The range is that average plus and minus its day-to-day spread. It is a trend, not a forecast. Days are UTC.</p>;
}

// ── every organization ───────────────────────────────────────────────────────

function Organizations({ period, onPeriod, onOpen }: { period: UsagePeriod; onPeriod: (period: UsagePeriod) => void; onOpen: (tenantId: string, label: string) => void }) {
  const { data, loading, error, refresh } = usePlatformUsage(period);
  const [exported, setExported] = useState<string | null>(null);
  const canExport = data !== null && data.organizations.length > 0;
  function exportCsv() {
    if (!data) return;
    const filename = platformCsvFilename(data);
    downloadCsv(filename, platformUsageCsv(data));
    setExported(filename);
  }
  return (
    <div className="page-stack analytics-page">
      <PageHeading title="Usage" description="What every organization spent and where this month will end. Tokens, calls and dollars: never what anyone asked or answered." actions={<PeriodControls period={period} onPeriod={(next) => { setExported(null); onPeriod(next); }} loading={loading} onRefresh={() => void refresh()} onExport={canExport ? exportCsv : undefined} />} />
      {exported && <p className="analytics-status" role="status">Downloaded {exported}</p>}
      {error && <Notice tone="error">{error}</Notice>}
      {data && !data.names_complete && <Notice tone="error">Some organization names could not be loaded, so those are shown by their id.</Notice>}
      {!data && loading && <Loading />}
      {data && <OrganizationsReport usage={data} stale={loading} onOpen={onOpen} />}
    </div>
  );
}

function OrganizationsReport({ usage, stale, onOpen }: { usage: PlatformUsage; stale: boolean; onOpen: (tenantId: string, label: string) => void }) {
  if (usage.organizations.length === 0) {
    return <div className="empty-state empty-state--small"><h3>No usage in this period</h3><p>No organization asked a model between {formatDay(usage.first)} and {formatDay(usage.last)}. Try a longer period.</p></div>;
  }
  return (
    <div className="analytics-report">
      {/* The figures stay at full strength while new ones load; a thin moving line says that they are being replaced. */}
      {stale && <div className="analytics-updating" role="status"><span className="sr-only">Updating…</span></div>}
      <section className="analytics-stats" aria-label="Totals">
        <Stat label="Total tokens" value={formatTokens(usage.totals.total_tokens)} note={formatSpan(usage.first, usage.last)} />
        <Stat label="Cost" value={formatUsd(usage.totals.cost_usd)} note={costNote(usage.totals)} />
        <ProjectionStat projection={usage.projection} />
        <Stat label="Organizations" value={formatTokens(usage.organizations.length)} note="with use in this period" />
      </section>
      <OrganizationsUsageTable organizations={usage.organizations} whole={usage.totals.total_tokens} onOpen={onOpen} />
      <div className={`usage-charts${hasModelShare(usage.by_model) ? "" : " usage-charts--single"}`}>
        <CostTrendChart projection={usage.projection} budget={null} title="Platform cost this month" />
        <ModelCostShare models={usage.by_model} />
      </div>
      <ProjectionNote projection={usage.projection} />
    </div>
  );
}

// ── one organization ─────────────────────────────────────────────────────────

function Organization({ tenantId, label, period, onPeriod, onBack }: { tenantId: string; label: string; period: UsagePeriod; onPeriod: (period: UsagePeriod) => void; onBack: () => void }) {
  const { data, loading, error, refresh } = useOrganizationUsage(tenantId, period);
  const title = data ? organizationLabel(data) : label;
  const [exported, setExported] = useState<string | null>(null);
  const canExport = data !== null && !(data.totals.total_tokens === 0 && data.totals.calls === 0);
  function exportCsv() {
    if (!data) return;
    const filename = organizationCsvFilename(data);
    downloadCsv(filename, organizationUsageCsv(data));
    setExported(filename);
  }
  return (
    <div className="page-stack analytics-page">
      <button type="button" className="back-link" onClick={onBack}><ArrowLeft size={16} aria-hidden="true" /> All organizations</button>
      <PageHeading title={title} description="Usage and cost of this organization. Counts and dollars only." actions={<PeriodControls period={period} onPeriod={(next) => { setExported(null); onPeriod(next); }} loading={loading} onRefresh={() => void refresh()} onExport={canExport ? exportCsv : undefined} />} />
      {exported && <p className="analytics-status" role="status">Downloaded {exported}</p>}
      {error && <Notice tone="error">{error}</Notice>}
      {data && !data.names_complete && <Notice tone="error">Some names could not be loaded, so a few people or workspaces are shown by a short id.</Notice>}
      {!data && loading && <Loading />}
      {data && <OrganizationReport usage={data} stale={loading} />}
      <p className="analytics-note"><a className="link-button" href={`${viewRoutes.organizations}?org=${encodeURIComponent(tenantId)}`}>Manage this organization</a>: its people, invitations, models and limits.</p>
    </div>
  );
}

function OrganizationReport({ usage, stale }: { usage: OrganizationDetail; stale: boolean }) {
  const modelNames = useMemo(() => new Map(usage.by_model.map((item) => [item.model, usageLabel(item)])), [usage.by_model]);
  const peopleNames = useMemo(() => new Map(usage.by_user.map((item) => [item.user_id, personName(item.user_id, item.name)])), [usage.by_user]);
  // Worked out from the same figures as the organization's own Analytics page: a model or a person that accounts for most of the use,
  // and a day far busier than usual. Nothing at all is a normal answer.
  const notes = useMemo(() => observations(usage as OrgUsage, (model) => modelNames.get(model) ?? model, (userId) => peopleNames.get(userId) ?? userId), [usage, modelNames, peopleNames]);

  if (usage.totals.total_tokens === 0 && usage.totals.calls === 0) {
    return <div className="empty-state empty-state--small"><h3>No usage in this period</h3><p>This organization asked no model between {formatDay(usage.first)} and {formatDay(usage.last)}. Try a longer period.</p></div>;
  }
  const whole = usage.totals.total_tokens;
  const perCall = tokensPerCall(usage.totals);
  const models: BreakdownRow[] = usage.by_model.map((item) => ({ key: item.model, label: usageLabel(item), usage: item }));
  const people = (projectId: string | null): BreakdownRow[] => usage.by_workspace_user
    .filter((row) => row.project_id === projectId)
    .sort((a, b) => b.total_tokens - a.total_tokens)
    .map((row) => ({ key: row.user_id, label: personName(row.user_id, row.name), usage: row }));
  const workspaces: BreakdownRow[] = usage.by_workspace.map((item) => ({ key: item.project_id ?? "none", label: workspaceName(item.project_id, item.name), note: item.project_id === null ? NO_WORKSPACE_NOTE : undefined, usage: item, children: people(item.project_id) }));
  const everyone: BreakdownRow[] = usage.by_user.map((item) => ({ key: item.user_id, label: personName(item.user_id, item.name), usage: item }));
  const views: BreakdownView[] = [
    { key: "model", tab: "By model", first: "Model", noun: "models", singular: "model", caption: "Usage and cost by model", rows: models, whole, money: true },
    { key: "workspace", tab: "By workspace", first: "Workspace", noun: "workspaces", singular: "workspace", caption: "Usage and cost by workspace, each with the people who used it", rows: workspaces, whole, childNoun: "people", money: true },
    { key: "person", tab: "By person", first: "Person", noun: "people", singular: "person", caption: "Usage and cost by person", rows: everyone, whole, money: true }
  ];
  return (
    <div className="analytics-report">
      {/* The figures stay at full strength while new ones load; a thin moving line says that they are being replaced. */}
      {stale && <div className="analytics-updating" role="status"><span className="sr-only">Updating…</span></div>}
      <section className="analytics-stats" aria-label="Totals">
        <Stat label="Total tokens" value={formatTokens(usage.totals.total_tokens)} note={formatSpan(usage.first, usage.last)} />
        <Stat label="Cost" value={formatUsd(usage.totals.cost_usd)} note={costNote(usage.totals)} />
        <ProjectionStat projection={usage.projection} />
        <Stat label="Model calls" value={formatTokens(usage.totals.calls)} note={perCall === null ? undefined : `${formatTokens(perCall)} tokens per call`} />
      </section>
      {notes.length > 0 && (
        <aside className="usage-note" aria-label="Worth noting">
          <Lightbulb size={18} aria-hidden="true" />
          <ul>{notes.map((note) => <li key={note}>{note}</li>)}</ul>
        </aside>
      )}
      <div className={`usage-charts${hasModelShare(usage.by_model) ? "" : " usage-charts--single"}`}>
        <CostTrendChart projection={usage.projection} budget={usage.budget ?? null} />
        <ModelCostShare models={usage.by_model} />
      </div>
      <TokenChart days={usage.by_day} />
      <UsageBreakdown views={views} />
      <ProjectionNote projection={usage.projection} />
      <p className="analytics-note">Tokens are as the model providers reported them. Days are UTC. A model call is one request to a model; an agent run makes several.</p>
    </div>
  );
}
