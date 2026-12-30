"use client";

import { useId, useState, type CSSProperties } from "react";

import { SearchField } from "@/components/ui/search-field";
import { INITIAL_ROWS } from "@/features/analytics/usage-breakdown";
import { StateBadge } from "@/features/platform/limits-panel";
import { barWidth, formatShare, formatTokens } from "@/lib/org-usage";
import { formatRange, formatUsd, organizationLabel, type OrganizationUsage } from "@/lib/platform-usage";
import { filterRows } from "@/lib/usage-view";

/** What every organization used and spent, as a card: the first few (largest first, as the API sends them) and the rest on request, a search
 *  once there is more than a handful, and each organization's cost, projected month-end and budget. This is the answer to the page's
 *  question, so it comes before the charts. The columns have fixed widths; a narrow card drops the share, then the month-end. */
export function OrganizationsUsageTable({ organizations, whole, onOpen }: { organizations: OrganizationUsage[]; whole: number; onOpen: (tenantId: string, label: string) => void }) {
  const id = useId();
  const [query, setQuery] = useState("");
  const [all, setAll] = useState(false);
  const rows = organizations.map((org) => ({ org, label: organizationLabel(org) }));
  const searching = query.trim() !== "";
  const matches = searching ? filterRows(rows, query) : rows;
  const shown = searching || all ? matches : matches.slice(0, INITIAL_ROWS);
  const total = rows.length;
  const count = shown.length === total ? `Showing ${total} ${total === 1 ? "organization" : "organizations"}` : `Showing ${shown.length} of ${total} organizations`;

  return (
    <section className="usage-card" aria-labelledby={`${id}-title`}>
      <header className="usage-card__head">
        <div><h2 id={`${id}-title`}>By organization</h2><p>Open one to see its models, workspaces and people.</p></div>
        {total > INITIAL_ROWS && <SearchField label="Search organizations" value={query} onChange={setQuery} />}
      </header>
      {shown.length === 0 ? <p className="usage-card__empty">No organization matches “{query.trim()}”.</p> : (
        <table className="ubreak ubreak--money">
          <caption className="sr-only">Usage and cost by organization</caption>
          <colgroup><col /><col /><col className="u-wide" /><col /><col className="u-wider" /><col /></colgroup>
          <thead><tr><th scope="col">Organization</th><th scope="col" className="num">Tokens</th><th scope="col" className="num u-wide">Share</th><th scope="col" className="num">Cost</th><th scope="col" className="num u-wider">Month-end</th><th scope="col" className="num">Budget</th></tr></thead>
          <tbody>
            {shown.map(({ org, label }, position) => (
              <tr key={org.tenant_id} className="ubreak__row" style={{ "--i": Math.min(position, 12) } as CSSProperties}>
                <th scope="row"><button type="button" className="link-button" aria-label={`Open ${label}`} onClick={() => onOpen(org.tenant_id, label)}>{label}</button></th>
                <td className="num"><strong>{formatTokens(org.totals.total_tokens)}</strong></td>
                <td className="num u-wide"><span className="ushare"><span className="ushare__pct">{formatShare(org.totals.total_tokens, whole)}</span><span className="ushare__bar" aria-hidden="true"><span style={{ width: `${barWidth(org.totals.total_tokens, whole)}%` }} /></span></span></td>
                <td className="num">{formatUsd(org.totals.cost_usd)}{org.totals.unpriced_calls > 0 && <small className="usage-sub">{formatTokens(org.totals.unpriced_calls)} unpriced</small>}</td>
                <td className="num u-wider">{formatUsd(org.projection.cost_usd.expected)}<small className="usage-sub">{org.projection.basis_days === 0 ? "so far" : formatRange(org.projection.cost_usd)}</small></td>
                <td className="num">{org.budget == null ? <span className="muted">None</span> : <><StateBadge state={org.budget.state} /><small className="usage-sub">{formatUsd(org.budget.spent_usd)} of {formatUsd(org.budget.monthly_budget_usd)}{org.budget.mode === "soft" ? " (soft)" : ""}</small></>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <footer className="ubreak__foot">
        <span>{count}</span>
        {!searching && total > INITIAL_ROWS && <button type="button" className="ubreak__action" aria-expanded={all} onClick={() => setAll(!all)}>{all ? `Show the top ${INITIAL_ROWS}` : `Show all ${total}`}</button>}
      </footer>
    </section>
  );
}
