import { ShareDonut } from "@/features/analytics/share-donut";
import { usageLabel } from "@/lib/model-labels";
import { formatTokens } from "@/lib/org-usage";
import { formatUsd, type MoneyTotals } from "@/lib/platform-usage";

type Models = Array<MoneyTotals & { model: string; model_id?: string | null }> | undefined;

/** Whether there is a share to draw: at least two models to compare, by cost when any is priced, else by tokens. A ring of one slice
 *  says nothing the table does not, so it is left out and the page gives its room to the chart. */
export function hasModelShare(models: Models): boolean {
  if (models === undefined) return false;
  const priced = models.filter((item) => item.cost_usd > 0);
  return (priced.length > 0 ? priced : models.filter((item) => item.total_tokens > 0)).length >= 2;
}

/** Which models the money goes to: a share of the priced spend. With no price on any model it falls back to tokens and says so,
 *  rather than drawing an empty ring. Calls with no price are left out of the cost, and the note says that too. */
export function ModelCostShare({ models }: { models: Models }) {
  if (models === undefined || !hasModelShare(models)) return null; // an API that predates it sends none; one model is no share
  const cost = models.reduce((sum, item) => sum + item.cost_usd, 0);
  const unpriced = models.reduce((sum, item) => sum + item.unpriced_calls, 0);
  if (cost > 0) {
    return <div className="usage-card"><ShareDonut title="Cost by model" items={models.map((item) => ({ label: usageLabel(item), value: item.cost_usd }))} format={formatUsd} total={formatUsd(cost)} note={unpriced > 0 ? `${formatTokens(unpriced)} calls had no price and are not in these shares.` : undefined} /></div>;
  }
  const tokens = models.reduce((sum, item) => sum + item.total_tokens, 0);
  return <div className="usage-card"><ShareDonut title="Tokens by model" items={models.map((item) => ({ label: usageLabel(item), value: item.total_tokens }))} format={formatTokens} total={formatTokens(tokens)} note="No model here has a price yet, so these are shares of tokens, not of cost." /></div>;
}
