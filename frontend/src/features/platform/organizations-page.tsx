"use client";

import { Plus, RefreshCw } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useMemo, useState } from "react";

import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { PageHeading } from "@/components/ui/page-heading";
import { SearchField } from "@/components/ui/search-field";
import { Skeleton } from "@/components/ui/skeleton";
import { StateBadge } from "@/features/platform/limits-panel";
import { OrganizationDetail } from "@/features/platform/organization-detail";
import { useOrganizations } from "@/hooks/use-organizations";
import { useWorkspaceUser } from "@/hooks/use-workspace-user";
import { formatUsd } from "@/lib/platform-usage";
import { createdLabel, DOMAIN_STATE_LABEL, filterOrganizations, initialsOf, organizationName, type OrganizationItem } from "@/lib/organizations";

/** Organizations (platform supervisor only): create one, see its people and remove them, invite people, and choose which models it may
 *  use. A person is a name, an e-mail address and a role: never anything they asked or answered. Who may do this is the API's decision. */
export default function OrganizationsPage() {
  const user = useWorkspaceUser();
  if (user.platform == null) {
    return <div className="empty-state empty-state--small" role="alert"><h3>Only the platform supervisor can manage organizations</h3><p>An organization&apos;s own administrators manage its people under Members.</p></div>;
  }
  return <Manager />;
}

/** Which organization is open is in the address (/app/organizations?org=<id>), so the browser's Back button and the menu's
 *  Organizations entry both lead back to the list, and a link from another page opens one directly. */
function Manager() {
  const organizations = useOrganizations();
  const router = useRouter();
  const params = useSearchParams();
  const id = params.get("org");
  const created = params.get("created") === "1";

  if (id) {
    const found = organizations.data?.find((item) => item.tenant_id === id);
    if (found) {
      return <OrganizationDetail organization={found} initialTab={params.get("tab")} welcome={created ? `${organizationName(found)} was created. Set its models and limits, and invite more people.` : null} onBack={() => router.push("/app/organizations")} />;
    }
    // The list has not arrived yet: a skeleton, not a flash of the list.
    if (!organizations.data && !organizations.error) {
      return <div className="page-stack analytics-page org-page"><Skeleton className="skeleton--block" /></div>;
    }
  }
  return (
    <List
      organizations={organizations}
      notFound={id !== null && organizations.data !== null}
      onOpen={(item) => router.push(`/app/organizations?org=${encodeURIComponent(item.tenant_id)}`)}
    />
  );
}

// ── the list, and creating one ───────────────────────────────────────────────

function List({ organizations, onOpen, notFound }: { organizations: ReturnType<typeof useOrganizations>; onOpen: (item: OrganizationItem) => void; notFound: boolean }) {
  const { data, loading, error, refresh } = organizations;
  const [search, setSearch] = useState("");
  const shown = useMemo(() => filterOrganizations(data ?? [], search), [data, search]);

  return (
    <div className="page-stack analytics-page org-page">
      <PageHeading
        title="Organizations"
        description="Each organization has its own people, domains and models."
        actions={<>
          <Button variant="secondary" onClick={() => void refresh()} disabled={loading} icon={<RefreshCw size={16} />}>Refresh</Button>
          <Link className="button button--secondary" href="/app/organizations/defaults">Default models</Link>
          <Link className="button button--primary" href="/app/organizations/new"><Plus size={16} aria-hidden="true" /> New organization</Link>
        </>}
      />
      {error && <Notice tone="error">{error}</Notice>}
      {notFound && <Notice tone="error">That organization was not found. It may have been removed in WorkOS.</Notice>}
      <div className="org-toolbar">
        <SearchField value={search} onChange={setSearch} label="Search organizations" />
        {data && <span className="muted">{search.trim() === "" ? `${data.length} ${data.length === 1 ? "organization" : "organizations"}` : `${shown.length} of ${data.length}`}</span>}
      </div>
      {!data && loading && <Skeleton className="skeleton--block" />}
      {data && data.length === 0 && <div className="empty-state empty-state--small"><h3>No organizations yet</h3><p>Create the first one with New organization.</p></div>}
      {data && data.length > 0 && shown.length === 0 && <p className="muted">No organization matches “{search}”.</p>}
      {shown.length > 0 && (
        <div className="org-table-wrap">
          <table className="org-table">
            <caption className="sr-only">Organizations</caption>
            <thead><tr><th scope="col">Organization</th><th scope="col">Domain</th><th scope="col">People</th><th scope="col">Budget this month</th><th scope="col"><span className="sr-only">Actions</span></th></tr></thead>
            <tbody>
              {shown.map((item) => {
                const title = organizationName(item);
                const created = createdLabel(item.created_at);
                const [first, ...more] = item.domains ?? [];
                return (
                  <tr key={item.tenant_id}>
                    <th scope="row">
                      <span className="org-name"><span className="org-tile" aria-hidden="true">{initialsOf(title)}</span><span><button type="button" className="link-button" aria-label={`Open ${title}`} onClick={() => onOpen(item)}>{title}</button>{created && <small className="muted">{created}</small>}</span></span>
                    </th>
                    <td>{first ? <span className="org-domain">{first.domain}<span className={`domain-badge domain-badge--${first.state}`}>{DOMAIN_STATE_LABEL[first.state]}</span>{more.length > 0 && <small className="muted">+{more.length} more</small>}</span> : <span className="muted">No domain</span>}</td>
                    <td>{item.members === 0 ? <button type="button" className="link-button" onClick={() => onOpen(item)}>Invite people</button> : item.members == null ? "—" : <>{item.members} {item.members === 1 ? "person" : "people"}</>}</td>
                    <td><BudgetCell item={item} /></td>
                    <td className="num"><Button variant="secondary" aria-label={`Manage ${title}`} onClick={() => onOpen(item)}>Manage</Button></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

/** What an organization has spent this month, against its budget when the supervisor set one. */
function BudgetCell({ item }: { item: OrganizationItem }) {
  if (item.budget) {
    const { monthly_budget_usd: budget, spent_usd: spent, percent, state } = item.budget;
    return <>{formatUsd(spent)} of {formatUsd(budget)}{percent !== null ? ` (${percent}%)` : ""} <StateBadge state={state} /></>;
  }
  return <>{item.spent_usd ? `${formatUsd(item.spent_usd)} spent · ` : ""}<span className="muted">no budget set</span></>;
}
