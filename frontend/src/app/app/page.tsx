"use client";

import { useRouter } from "next/navigation";

import { viewRoutes } from "@/components/layout/app-shell";
import OverviewPage from "@/features/overview/overview-page";
import { useWorkspaceUser } from "@/hooks/use-workspace-user";

export default function ApplicationPage() {
  const user = useWorkspaceUser();
  const router = useRouter();
  return <OverviewPage user={user} onNavigate={(view, id) => router.push(id ? view === "chat" ? `/app/chat?conversation=${encodeURIComponent(id)}` : `/app/documents/${encodeURIComponent(id)}` : viewRoutes[view])} />;
}
