export type RunTone = "amber" | "green" | "red" | "grey" | "neutral";

const KNOWN: Record<string, { label: string; tone: RunTone }> = {
  awaiting_approval: { label: "Needs approval", tone: "amber" },
  approved: { label: "Approved", tone: "green" },
  completed: { label: "Completed", tone: "green" },
  rejected: { label: "Rejected", tone: "red" },
  expired: { label: "Expired", tone: "grey" }
};

/** How a run's status reads on its row: a short label and the colour of its chip. An unknown status is humanised, in neutral. */
export function runStatus(status: string): { label: string; tone: RunTone } {
  const known = KNOWN[status];
  if (known) return known;
  const text = status.replaceAll("_", " ").trim();
  return { label: text ? text.charAt(0).toUpperCase() + text.slice(1) : "Unknown", tone: "neutral" };
}
