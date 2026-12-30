import Link from "next/link";

/** The two halves of the Agents area: running things, and the agents themselves. */
export function AgentsTabs({ active }: { active: "runs" | "library" }) {
  return (
    <nav className="agents-tabs" aria-label="Agents views">
      <Link href="/app/agents" aria-current={active === "runs" ? "page" : undefined} className={active === "runs" ? "is-active" : ""}>Runs</Link>
      <Link href="/app/agents/library" aria-current={active === "library" ? "page" : undefined} className={active === "library" ? "is-active" : ""}>Agent library</Link>
    </nav>
  );
}
