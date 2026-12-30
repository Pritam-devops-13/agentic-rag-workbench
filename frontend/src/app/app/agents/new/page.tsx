import type { Metadata } from "next";

import AgentStudioPage from "@/features/agents/library/agent-studio-page";

export const metadata: Metadata = { title: "New agent" };

/** `?from=<platform agent>` makes the organization's own copy of that agent; without it the agent is written from scratch. */
export default async function NewAgentRoute({ searchParams }: { searchParams: Promise<{ from?: string | string[] }> }) {
  const { from } = await searchParams;
  return <AgentStudioPage from={typeof from === "string" && from ? from : undefined} />;
}
