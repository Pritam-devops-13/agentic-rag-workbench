"use client";

import { AlertTriangle, BrainCircuit, LoaderCircle, RefreshCw } from "lucide-react";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, type ReactNode } from "react";

import { AppShell, viewRoutes, type WorkspaceView } from "@/components/layout/app-shell";
import { SignInScreen } from "@/components/layout/sign-in-screen";
import { AccessCheckFailed, CheckingAccess, WaitingForAccess } from "@/components/layout/waiting-for-access";
import { Button } from "@/components/ui/button";
import { usePendingApprovals } from "@/hooks/use-access-requests";
import { useAuth } from "@/hooks/use-auth";
import { useMyWorkspaces } from "@/hooks/use-chat-review";
import { WorkspaceUserProvider } from "@/hooks/use-workspace-user";
import { PRODUCT_NAME } from "@/lib/brand";

export function AuthenticatedShell({ children }: { children: ReactNode }) {
  const { user, loading, error, retry, signIn, signOut } = useAuth();
  const pathname = usePathname();
  const router = useRouter();
  const isAdmin = user?.features?.access_admin === true;
  // The platform supervisor signed in under the platform organization: no workspace to wait for, only the platform console.
  const isPlatform = user?.platform != null;
  const pendingApprovals = usePendingApprovals(isAdmin);
  // An administrator may read any workspace's chats; everyone else only those of a workspace they own, which the API says.
  // The same answer also says whether they are in a workspace at all (administrators are never gated, so they ask nothing).
  const { state: workspaces, checking, retry: checkAgain } = useMyWorkspaces(user !== null && !isAdmin && !isPlatform);
  const ownsWorkspace = workspaces.status === "ready" && workspaces.owns;
  // "/app/access-overview" also starts with "/app/access", so it is asked first.
  const active: WorkspaceView = pathname.startsWith("/app/observability")
    ? "observability"
    : pathname.startsWith("/app/access-overview")
      ? "access-overview"
      : pathname.startsWith("/app/access")
        ? "access"
        : pathname.startsWith("/app/documents")
          ? "documents"
          : pathname.startsWith("/app/agents")
            ? "agents"
            : pathname.startsWith("/app/prompts")
              ? "prompts"
              : pathname.startsWith("/app/datasets")
                ? "datasets"
                : pathname.startsWith("/app/chat")
                ? "chat"
                : pathname.startsWith("/app/channels")
                  ? "channels"
                  : pathname.startsWith("/app/requests")
                    ? "requests"
                    : pathname.startsWith("/app/approvals")
                      ? "approvals"
                      : pathname.startsWith("/app/workspace-chats")
                        ? "workspace-chats"
                        : pathname.startsWith("/app/monitoring")
                          ? "monitoring"
                          : pathname.startsWith("/app/workspaces")
                            ? "workspaces"
                            : pathname.startsWith("/app/analytics")
                              ? "analytics"
                              : pathname.startsWith("/app/usage")
                                ? "usage"
                                : pathname.startsWith("/app/organizations")
                                  ? "organizations"
                                  : pathname.startsWith("/app/drift")
                                    ? "drift"
                                    : "overview";

  // A bookmarked or typed URL for a feature this organization does not have goes to the overview.
  const hidden = user && !isPlatform && (((active === "documents" || active === "observability") && user.features?.[active] === false) || ((active === "access" || active === "access-overview" || active === "approvals" || active === "monitoring" || active === "workspaces" || active === "datasets") && user.features?.access_admin !== true) || (active === "analytics" && user.features?.usage_admin !== true) || active === "usage" || active === "organizations" || active === "drift");
  // The console has four pages (Usage, Organizations, Drift, Observability); anything else a supervisor types goes to Usage.
  const strayPlatform = isPlatform && active !== "observability" && active !== "usage" && active !== "organizations" && active !== "drift";
  useEffect(() => {
    if (hidden) router.replace(viewRoutes.overview);
    else if (strayPlatform) router.replace(viewRoutes.usage);
  }, [hidden, strayPlatform, router]);

  if (loading || hidden || strayPlatform) {
    return <div className="auth-screen"><div className="auth-loading"><span className="brand-mark brand-mark--large"><BrainCircuit size={28} /></span><LoaderCircle className="spin" size={22} /><p>Opening your workspace…</p></div></div>;
  }
  if (error) {
    return <div className="auth-screen"><div className="auth-card"><span className="auth-card-icon auth-card-icon--error"><AlertTriangle /></span><h1>We couldn&apos;t open {PRODUCT_NAME}</h1><p>{error}</p><Button onClick={() => void retry()} icon={<RefreshCw size={17} />}>Try again</Button></div></div>;
  }
  if (!user) return <SignInScreen onSignIn={signIn} />;

  // Someone who is not an administrator and not in a workspace (or whose answer is not in yet) has Chat and nothing else; every
  // other page is replaced. A failed lookup is never read as "no workspace", and never opens the menu either.
  const gated = !isAdmin && !isPlatform && workspaces.status !== "idle" && !(workspaces.status === "ready" && workspaces.count > 0);
  const replacement = !gated || active === "chat"
    ? null
    : workspaces.status === "ready"
      ? <WaitingForAccess checking={checking} onCheckAgain={checkAgain} />
      : workspaces.status === "failed"
        ? <AccessCheckFailed onRetry={checkAgain} />
        : <CheckingAccess />;

  return (
    <WorkspaceUserProvider user={user}>
      <AppShell
        user={user}
        active={active}
        onNavigate={(view) => router.push(viewRoutes[view])}
        onSignOut={signOut}
        pendingApprovals={pendingApprovals}
        ownsWorkspace={ownsWorkspace}
        chatOnly={gated}
      >
        {replacement ?? children}
      </AppShell>
    </WorkspaceUserProvider>
  );
}
