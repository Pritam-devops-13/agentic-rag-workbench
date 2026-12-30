"use client";

import { ArrowLeft, ArrowUpRight, Box, ChevronRight, Gauge, RefreshCw, Trash2, Users, Wallet } from "lucide-react";
import Link from "next/link";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { Skeleton } from "@/components/ui/skeleton";
import { InvitePanel } from "@/features/platform/invite-panel";
import { ChangesTable, LimitsView, StateBadge, workspaceNames } from "@/features/platform/limits-panel";
import { CHANGES_PAGE, useOlderChanges, useOrganizationLimits } from "@/hooks/use-limits";
import { usePeople } from "@/hooks/use-organizations";
import { modelCount } from "@/lib/limits";
import { labeller, labelsFrom } from "@/lib/model-labels";
import { viewRoutes } from "@/components/layout/app-shell";
import { adminCount, createdLabel, DOMAIN_STATE_LABEL, initialsOf, organizationName, roleLabel, type OrganizationItem } from "@/lib/organizations";
import { formatUsd } from "@/lib/platform-usage";

type Tab = "members" | "invitations" | "limits" | "changes";
/** What a summary card takes you to: a tab, and the control on it to put the cursor on. */
type Target = "budget" | "mode" | "models" | "people";

/** The first control for ``target`` that can take focus (a budget box is disabled while "No budget" is ticked, so its tick box is
 *  next). Returns false while the tab has not drawn it yet. */
function focusTarget(panel: HTMLElement | null, target: Target): boolean {
  if (!panel) return false;
  const selectors: Record<Target, string[]> = {
    budget: ['[data-org-focus="budget"]', '[data-org-focus="budget-off"]'],
    mode: ['[data-org-focus="mode"]:checked', '[data-org-focus="budget"]', '[data-org-focus="budget-off"]'],
    models: ['[data-org-focus="models"]:checked'],
    people: ['[data-org-focus="people"]']
  };
  for (const selector of selectors[target]) {
    const element = panel.querySelector<HTMLElement>(selector);
    if (element && !element.matches(":disabled")) { // a control inside a disabled fieldset counts too
      element.focus();
      element.scrollIntoView?.({ block: "center", behavior: "smooth" });
      return true;
    }
  }
  return false;
}

const when = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeZone: "UTC" });

/** One organization (platform supervisor only): who is in it, who is invited, which models and limits it has, and what was changed.
 *  A summary row stays above the tabs, so the budget and the models are in view whichever tab is open. */
export function OrganizationDetail({ organization, welcome, onBack, initialTab }: { organization: OrganizationItem; welcome: string | null; onBack: () => void; /** From a link (?tab=limits): which tab to open first. */ initialTab?: string | null }) {
  const ids = useId();
  const name = organizationName(organization);
  const people = usePeople(organization.tenant_id);
  const limits = useOrganizationLimits(organization.tenant_id);
  const { members, invitations, removing, remove, refresh } = people;
  const [tab, setTab] = useState<Tab>((["members", "invitations", "limits", "changes"] as const).find((key) => key === initialTab) ?? "members");
  const panel = useRef<HTMLDivElement>(null);
  const [wanted, setWanted] = useState<{ tab: Tab; target: Target } | null>(null);
  const [confirming, setConfirming] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ tone: "success" | "error"; text: string } | null>(null);
  const list = members.data ?? [];
  const admins = adminCount(list);
  const waiting = (invitations.data ?? []).filter((item) => item.state === "pending").length;
  const created = createdLabel(organization.created_at);

  // A summary card opens the tab where its figure is set, and puts the cursor on that control once the tab has drawn it.
  useEffect(() => {
    if (!wanted || tab !== wanted.tab) return;
    if (focusTarget(panel.current, wanted.target)) queueMicrotask(() => setWanted(null));
  }, [wanted, tab, limits.data, members.data]);
  const go = (next: Tab, target: Target) => { setTab(next); setWanted({ tab: next, target }); };

  async function confirmRemove(userId: string, who: string) {
    setNotice(null);
    const result = await remove(userId);
    setConfirming(null);
    setNotice(result.ok ? { tone: "success", text: `${who} was removed from ${name}.` } : { tone: "error", text: result.message });
  }

  const tabs: Array<{ key: Tab; label: string }> = [
    { key: "members", label: members.data ? `Members (${list.length})` : "Members" },
    { key: "invitations", label: invitations.data ? `Invitations (${waiting})` : "Invitations" },
    { key: "limits", label: "Limits & Models" },
    { key: "changes", label: "Changes" }
  ];

  return (
    <div className="page-stack analytics-page org-page">
      <nav aria-label="Breadcrumb" className="org-crumbs"><button type="button" className="link-button" onClick={onBack}>Organizations</button><span aria-hidden="true"> / </span><span aria-current="page">{name}</span></nav>
      <header className="org-head">
        <span className="org-tile org-tile--lg" aria-hidden="true">{initialsOf(name)}</span>
        <div className="org-head__text">
          <h1>{name}</h1>
          <p className="muted">
            {(organization.domains ?? []).length === 0 ? "No domain" : (organization.domains ?? []).map((item, n) => <span key={item.domain}>{n > 0 && ", "}{item.domain} <span className={`domain-badge domain-badge--${item.state}`}>{DOMAIN_STATE_LABEL[item.state]}</span></span>)}
            {created && <> · {created}</>}
          </p>
        </div>
        <div className="org-head__actions">
          <Button variant="secondary" onClick={onBack} icon={<ArrowLeft size={16} />}>Back to organizations</Button>
          <Button variant="secondary" onClick={() => { void refresh(); void limits.refresh(); }} icon={<RefreshCw size={16} />}>Refresh</Button>
        </div>
      </header>
      {welcome && <Notice tone="success">{welcome}</Notice>}
      {notice && <Notice tone={notice.tone}>{notice.text}</Notice>}

      <Summary limits={limits.data} people={members.data ? { count: list.length, admins } : null} go={go} usageHref={`${viewRoutes.usage}?org=${encodeURIComponent(organization.tenant_id)}&name=${encodeURIComponent(name)}`} />

      <div className="saved-tabs">
        <div className="saved-tabs__list" role="tablist" aria-label="This organization">
          {tabs.map((item) => <button key={item.key} type="button" role="tab" id={`${ids}-${item.key}-tab`} aria-selected={tab === item.key} aria-controls={`${ids}-panel`} className={tab === item.key ? "is-active" : ""} onClick={() => setTab(item.key)}>{item.label}</button>)}
        </div>
      </div>

      <div role="tabpanel" id={`${ids}-panel`} aria-labelledby={`${ids}-${tab}-tab`} className="page-stack" ref={panel}>
        {tab === "members" && (
          <div className="org-detail">
            <section className="org-card" aria-labelledby={`${ids}-people`}>
              <div><h2 id={`${ids}-people`} tabIndex={-1} data-org-focus="people">People</h2><p className="muted">Everyone with a membership in {name}.</p></div>
              {members.error && <Notice tone="error">{members.error}</Notice>}
              {!members.data && members.loading && <Skeleton className="skeleton--block" />}
              {members.data && list.length === 0 && <p className="muted">No one is in this organization yet. Add its first administrator on the right.</p>}
              {list.length > 0 && (
                <div className="org-table-wrap">
                  <table className="usage-table">
                    <caption className="sr-only">The people of {name}</caption>
                    <thead><tr><th scope="col">Name</th><th scope="col">E-mail</th><th scope="col">Role</th><th scope="col"><span className="sr-only">Actions</span></th></tr></thead>
                    <tbody>
                      {list.map((person) => {
                        const onlyAdmin = person.role === "admin" && admins <= 1;
                        const asking = confirming === person.user_id;
                        return (
                          <tr key={person.user_id} className="usage-row">
                            <th scope="row">{person.name}</th>
                            <td>{person.email}</td>
                            <td>{roleLabel(person.role)}</td>
                            <td className="num">
                              {asking ? (
                                <span className="confirm-remove" role="group" aria-label={`Remove ${person.name}?`}>
                                  <Button variant="danger" disabled={removing !== null} onClick={() => void confirmRemove(person.user_id, person.name)}>{removing === person.user_id ? "Removing…" : "Remove"}</Button>
                                  <Button variant="ghost" disabled={removing !== null} onClick={() => setConfirming(null)}>Cancel</Button>
                                </span>
                              ) : (
                                <Button variant="ghost" disabled={onlyAdmin || removing !== null} title={onlyAdmin ? "The organization must keep at least one administrator." : undefined} aria-label={`Remove ${person.name}`} icon={<Trash2 size={15} />} onClick={() => setConfirming(person.user_id)}>Remove</Button>
                              )}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
              <p className="analytics-note">Removing a person ends their membership here. Their account stays, and they can be invited again. An organization keeps at least one administrator.</p>
            </section>
            <InvitePanel organization={organization} onSent={() => void refresh()} />
          </div>
        )}

        {tab === "invitations" && (
          <section className="org-card" aria-labelledby={`${ids}-invited`}>
            <div><h2 id={`${ids}-invited`}>Invitations</h2><p className="muted">Invitations that have not been accepted. An organization&apos;s administrators can resend or revoke them; the link itself is never shown.</p></div>
            {invitations.error && <Notice tone="error">{invitations.error}</Notice>}
            {!invitations.data && invitations.loading && <Skeleton className="skeleton--block" />}
            {invitations.data && invitations.data.length === 0 && <p className="muted">No invitation is waiting.</p>}
            {invitations.data && invitations.data.length > 0 && (
              <div className="org-table-wrap">
                <table className="usage-table">
                  <caption className="sr-only">Open invitations to {name}</caption>
                  <thead><tr><th scope="col">E-mail</th><th scope="col">Role</th><th scope="col">Status</th><th scope="col">Expires</th></tr></thead>
                  <tbody>
                    {invitations.data.map((item) => (
                      <tr key={item.id} className="usage-row">
                        <th scope="row">{item.email}</th>
                        <td>{item.role ? roleLabel(item.role) : <span className="muted">Role not recorded</span>}</td>
                        <td>{item.state === "pending" ? "Waiting to accept" : "Expired"}</td>
                        <td>{when.format(new Date(item.expires_at))}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        )}

        {tab === "limits" && (
          <>
            <LimitsView state={limits} />
            {limits.data && (
              <section className="org-card" aria-labelledby={`${ids}-recent`}>
                <header className="org-card__head org-card__head--split">
                  <div><h2 id={`${ids}-recent`}>Recent changes</h2><p className="muted">A record of changes to this organization&apos;s budget, limits and models.</p></div>
                  <Button variant="secondary" onClick={() => setTab("changes")}>View all changes</Button>
                </header>
                <ChangesTable lines={limits.data.audit} workspaces={workspaceNames(limits.data)} limit={5} labelOf={labeller(labelsFrom(limits.data.models))} />
              </section>
            )}
          </>
        )}

        {tab === "changes" && <Changes tenantId={organization.tenant_id} limits={limits} />}
      </div>
    </div>
  );
}

function SummaryCard({ icon, label, value, note, hint, onClick, href }: { icon: ReactNode; label: string; value: string; note?: ReactNode; /** Where it goes, in words: it is the control's own description. */ hint: string; onClick?: () => void; href?: string }) {
  const body = <><span className="org-summary-card__icon" aria-hidden="true">{icon}</span><div><span>{label}</span><strong>{value}</strong>{note && <small>{note}</small>}</div><span className="org-summary-card__go" aria-hidden="true">{href ? <ArrowUpRight size={16} /> : <ChevronRight size={16} />}</span></>;
  return href
    ? <Link className="org-summary-card org-summary-card--link" href={href} title={hint}>{body}<span className="sr-only">{hint}</span></Link>
    : <button type="button" className="org-summary-card org-summary-card--link" onClick={onClick} title={hint}>{body}<span className="sr-only">{hint}</span></button>;
}

/** The four figures that stay in view above the tabs. Each one leads somewhere: the budget to this organization's usage against it
 *  (the cost chart with the budget line), the others to the control that sets them. */
function Summary({ limits, people, go, usageHref }: { limits: ReturnType<typeof useOrganizationLimits>["data"]; people: { count: number; admins: number } | null; go: (tab: Tab, target: Target) => void; usageHref: string }) {
  const budget = limits?.limits.monthly_budget_usd ?? null;
  return (
    <section className="org-summary-row" aria-label="Summary">
      <SummaryCard icon={<Wallet size={20} />} label="Monthly budget" value={!limits ? "…" : budget === null ? "No budget" : formatUsd(budget)} note={limits && budget !== null ? <>{formatUsd(limits.status.spent_usd)} used{limits.status.percent !== null ? ` (${limits.status.percent}%)` : ""} <StateBadge state={limits.status.state} /></> : undefined} hint="View this organization's usage against its budget" href={usageHref} />
      <SummaryCard icon={<Gauge size={20} />} label="Limit type" value={!limits ? "…" : budget === null ? "None" : limits.limits.budget_mode === "hard" ? "Hard limit" : "Soft limit"} note={limits && budget === null ? "No budget to limit" : undefined} hint="Change what happens when the budget is used up" onClick={() => go("limits", "mode")} />
      <SummaryCard icon={<Box size={20} />} label="Allowed models" value={!limits ? "…" : modelCount(limits.effective_models)} note={limits ? (limits.limits.allowed_models !== null ? "Its own list" : "Platform default") : undefined} hint="Choose which models this organization can use" onClick={() => go("limits", "models")} />
      <SummaryCard icon={<Users size={20} />} label="Members" value={people ? `${people.count} active` : "…"} note={people ? `${people.admins} ${people.admins === 1 ? "administrator" : "administrators"}` : undefined} hint="See and manage this organization's people" onClick={() => go("members", "people")} />
    </section>
  );
}

/** Every recorded change to the organization's limits and models, newest first, older ones on request. */
function Changes({ tenantId, limits }: { tenantId: string; limits: ReturnType<typeof useOrganizationLimits> }) {
  const id = useId();
  const older = useOlderChanges(tenantId);
  const data = limits.data;
  if (!data) return <section className="org-card"><Skeleton className="skeleton--block" /></section>;
  const lines = [...data.audit, ...older.lines];
  const oldest = lines.at(-1)?.id;
  const more = !older.done && data.audit.length >= CHANGES_PAGE && oldest !== undefined;
  return (
    <section className="org-card" aria-labelledby={`${id}-changes`}>
      <div><h2 id={`${id}-changes`}>Changes</h2><p className="muted">Changes to this organization&apos;s budget, limits and models, with who made them. People added, invited or removed are not recorded here.</p></div>
      <ChangesTable lines={lines} workspaces={workspaceNames(data)} labelOf={labeller(labelsFrom(data.models))} />
      {older.error && <Notice tone="error">{older.error}</Notice>}
      {more && <div><Button variant="secondary" disabled={older.loading} onClick={() => void older.loadMore(oldest)}>{older.loading ? "Loading…" : "Show older changes"}</Button></div>}
    </section>
  );
}
