/** One figure with its label, shared by the organization's Analytics page and the platform supervisor's Usage page. */
export function Stat({ label, value, note }: { label: string; value: string; note?: string }) {
  return <div className="stat-card"><span>{label}</span><strong>{value}</strong>{note && <small>{note}</small>}</div>;
}
