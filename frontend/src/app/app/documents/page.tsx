"use client";

import DocumentsPage from "@/features/documents/documents-page";
import { useWorkspaceUser } from "@/hooks/use-workspace-user";

export default function DocumentsRoute() {
  const user = useWorkspaceUser();
  // The server says who may retry a job (features.job_replay); the screen does not guess from the role name.
  return <DocumentsPage canReplayJobs={user.features?.job_replay === true} isAdmin={user.features?.access_admin === true} />;
}
