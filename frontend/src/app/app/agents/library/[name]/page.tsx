import AgentStudioPage from "@/features/agents/library/agent-studio-page";

export default async function AgentStudioRoute({ params }: { params: Promise<{ name: string }> }) {
  const { name } = await params;
  return <AgentStudioPage name={decodeURIComponent(name)} />;
}
