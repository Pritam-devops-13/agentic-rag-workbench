"use client";

import { Save } from "lucide-react";
import { useId, useMemo, useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { Skeleton } from "@/components/ui/skeleton";
import { Audit, StateBadge } from "@/features/platform/limits-panel";
import { useOrgBudget } from "@/hooks/use-limits";
import { useModelLabels } from "@/hooks/use-model-labels";
import { modelsText, NO_WORKSPACE_SHARE_NOTE, parseAmount, shareLabel, type OrgBudget, type ShareLine } from "@/lib/limits";
import { formatTokens } from "@/lib/org-usage";
import { formatUsd } from "@/lib/platform-usage";

const keyOf = (line: ShareLine) => line.project_id ?? "none";

/** The organization's monthly budget, as the platform set it, and the administrator's split of it among workspaces. They can change
 *  the split only: the budget, tokens per minute and models are the platform supervisor's. The server refuses a split that adds up to
 *  more than the budget; this screen says so before it is sent. */
export function BudgetPanel() {
  const { data, loading, error, saving, saveShares } = useOrgBudget();
  // Kept here, not in the editor: a saved split gives the editor a new key, which would take its message with it.
  const [notice, setNotice] = useState<{ tone: "success" | "error"; text: string } | null>(null);

  async function save(shares: Array<{ project_id: string | null; amount_usd: number }>) {
    setNotice(null);
    const result = await saveShares(shares);
    setNotice(result.ok ? { tone: "success", text: "The split was saved. It applies to new requests at once." } : { tone: "error", text: result.message });
    return result;
  }

  return (
    <div className="page-stack">
      {error && <Notice tone="error">{error}</Notice>}
      {notice && <Notice tone={notice.tone}>{notice.text}</Notice>}
      {!data && loading && <Skeleton className="skeleton--block" />}
      {data && <Editor key={data.audit[0]?.id ?? "none"} data={data} saving={saving} onSave={save} />}
    </div>
  );
}

type Save = (shares: Array<{ project_id: string | null; amount_usd: number }>) => Promise<{ ok: true } | { ok: false; message: string }>;

function Editor({ data, saving, onSave }: { data: OrgBudget; saving: boolean; onSave: Save }) {
  const id = useId();
  const labelOf = useModelLabels();
  const budget = data.limits.monthly_budget_usd;
  const [text, setText] = useState<Record<string, string>>(() => Object.fromEntries(data.shares.map((line) => [keyOf(line), line.share_usd === null ? "" : String(line.share_usd)])));

  const parsed = useMemo(() => data.shares.map((line) => ({ line, value: parseAmount(text[keyOf(line)] ?? "") })), [data.shares, text]);
  const invalid = parsed.some((row) => row.value === undefined);
  const total = Math.round(parsed.reduce((sum, row) => sum + (typeof row.value === "number" ? row.value : 0), 0) * 10000) / 10000;
  const over = budget !== null && total > Math.round(budget * 10000) / 10000;
  const left = budget === null ? null : Math.round((budget - total) * 10000) / 10000;
  const problem = invalid ? "A share must be an amount in dollars, or blank for none." : over ? `These shares add up to ${formatUsd(total)}, more than the monthly budget of ${formatUsd(budget ?? 0)}.` : null;
  const changed = parsed.some((row) => (row.value ?? null) !== data.shares.find((line) => keyOf(line) === keyOf(row.line))?.share_usd);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (problem || budget === null) return;
    await onSave(parsed.flatMap((row) => (typeof row.value === "number" ? [{ project_id: row.line.project_id, amount_usd: row.value }] : [])));
  }

  const { limits, status } = data;
  return (
    <>
      <section className="budget-summary" aria-label="Your organization's limits">
        {budget === null
          ? <p><strong>No monthly budget is set.</strong> The platform has not set one for your organization, so there is nothing to split and nothing is refused for cost.</p>
          : <>
              <p>Monthly budget set by the platform: <strong>{formatUsd(budget)}</strong> · {limits.budget_mode === "hard" ? "requests are refused when it is used up" : "a soft limit: nothing is refused, it is only flagged"}</p>
              <p><strong>{formatUsd(status.spent_usd)}</strong> used so far this month{status.percent !== null ? ` (${status.percent}%)` : ""} <StateBadge state={status.state} /></p>
            </>}
        <p className="muted">Tokens per minute: {limits.tokens_per_minute === null ? "no limit" : formatTokens(limits.tokens_per_minute)} · Models: {modelsText(data.effective_models, labelOf)}</p>
      </section>

      {data.over_allocated && <Notice tone="error">{`The platform lowered your budget below the ${formatUsd(data.allocated_usd)} you had split. The budget applies now: split it again to match.`}</Notice>}

      <form className="analytics-section" onSubmit={(event) => void submit(event)} aria-labelledby={`${id}-title`}>
        <h2 id={`${id}-title`}>Split among workspaces</h2>
        <p className="analytics-note">A share caps what a workspace may spend this month. It is not reserved for it. A workspace with no share is held only by the organization&apos;s budget, and the lower limit always blocks.</p>
        <table className="usage-table">
          <caption className="sr-only">Monthly share of the budget for each workspace</caption>
          <thead><tr><th scope="col">Workspace</th><th scope="col" className="num">Spent this month</th><th scope="col" className="num">Share (USD)</th><th scope="col" className="num">Used</th></tr></thead>
          <tbody>
            {parsed.map(({ line, value }) => {
              const key = keyOf(line);
              const label = shareLabel(line);
              return (
                <tr key={key} className="usage-row">
                  <th scope="row">{label}{line.project_id === null && <small>{NO_WORKSPACE_SHARE_NOTE}</small>}</th>
                  <td className="num">{formatUsd(line.spent_usd)}</td>
                  <td className="num"><input className="share-input" inputMode="decimal" aria-label={`Share for ${label}`} aria-invalid={value === undefined} value={text[key] ?? ""} placeholder="No share" disabled={saving || budget === null} onChange={(event) => setText((current) => ({ ...current, [key]: event.target.value }))} /></td>
                  <td className="num">{typeof value === "number" && value > 0 ? `${Math.round((line.spent_usd / value) * 100)}%` : value === 0 ? "Blocked" : "—"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
        <p className="analytics-note">
          {budget === null ? "Nothing to split." : <>Allocated <strong>{formatUsd(total)}</strong> of {formatUsd(budget)}{left !== null && left >= 0 ? ` · ${formatUsd(left)} left to give out` : ""}</>}
        </p>
        {problem && <p className="chat-error" role="alert">{problem}</p>}
        <div className="workflow-form__footer"><span>Every change is recorded below with your id.</span><Button type="submit" disabled={saving || budget === null || problem !== null || !changed} icon={<Save size={16} />}>{saving ? "Saving…" : "Save split"}</Button></div>
      </form>

      <Audit labelOf={labelOf} lines={data.audit} workspaces={new Map(data.shares.filter((line) => line.project_id !== null && line.name !== null).map((line) => [line.project_id as string, line.name as string]))} />
    </>
  );
}
