import type { ChatAgentResponse } from "@/lib/types";

type Run = Pick<ChatAgentResponse, "agent_chain" | "agent_versions" | "prompt_versions">;

/** "front v2 → billing v3": the agents that answered, in order, each with the version that ran. Null for a run that was not
 *  a library agent's (the built-in agent has no chain). */
export function answeredBy(run: Run): string | null {
  if (!run.agent_chain?.length) return null;
  return run.agent_chain.map((name) => (run.agent_versions?.[name] ? `${name} v${run.agent_versions[name]}` : name)).join(" → ");
}

/** "agent_step v2, agent_supervisor_select v1": the prompts the answer was made with, by name. Null when none is known. */
export function promptsUsed(run: Run): string | null {
  const entries = Object.entries(run.prompt_versions ?? {}).sort(([a], [b]) => a.localeCompare(b));
  return entries.length ? entries.map(([name, label]) => `${name} ${label}`).join(", ") : null;
}
