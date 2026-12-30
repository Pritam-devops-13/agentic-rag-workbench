import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import type { User } from "@/lib/types";

import { AuthenticatedShell } from "./authenticated-shell";

const router = { push: vi.fn(), replace: vi.fn() };
let pathname = "/app";
let user: User | null = null;
vi.mock("next/navigation", () => ({ usePathname: () => pathname, useRouter: () => router }));
vi.mock("@/hooks/use-access-requests", () => ({ usePendingApprovals: () => null }));
vi.mock("@/hooks/use-auth", () => ({ useAuth: () => ({ user, loading: false, error: null, retry: vi.fn(), signIn: vi.fn(), signOut: vi.fn() }) }));
const apiRequest = vi.fn();
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiRequest: (...args: unknown[]) => apiRequest(...args)
}));

const admin: User = { workos_id: "user_1", tenant_id: "org_1", role: "admin", features: { access_admin: true } };
const member: User = { workos_id: "user_2", tenant_id: "org_1", role: "member", features: { access_admin: false } };
const space = (manage = false) => ({ id: "p1", name: "Finance", description: "", collection_count: 1, can: { edit: true, manage } });
const WAITING = "You are not in a workspace yet. An administrator will add you to one. Until then you can only use Chat.";

function open(at: string, as: User) {
  pathname = at;
  user = as;
  return render(<AuthenticatedShell><p>page content</p></AuthenticatedShell>);
}
const sidebar = () => within(screen.getByRole("complementary", { name: "Primary navigation" }));
const navItems = () => sidebar().queryAllByRole("link").filter((b) => b.classList.contains("nav-item")).map((b) => b.textContent?.trim());

beforeEach(() => {
  apiRequest.mockReset();
  router.push.mockReset();
  router.replace.mockReset();
});
afterEach(cleanup);

describe("a member who is not in a workspace", () => {
  it("sees only Chat in the menu, on desktop and in the opened mobile menu, and can still sign out", async () => {
    apiRequest.mockResolvedValue([]);
    open("/app/chat", member);
    await waitFor(() => expect(apiRequest).toHaveBeenCalledWith("/projects"));
    expect(navItems()).toEqual(["Chat"]);
    fireEvent.click(screen.getByRole("button", { name: "Open navigation" }));
    expect(navItems()).toEqual(["Chat"]);
    expect(screen.getByRole("button", { name: "Sign out" })).toBeInTheDocument();
  });

  it("uses Chat normally: its page renders and the entry navigates", async () => {
    apiRequest.mockResolvedValue([]);
    open("/app/chat", member);
    await waitFor(() => expect(apiRequest).toHaveBeenCalled());
    expect(screen.getByText("page content")).toBeInTheDocument();
    expect(screen.queryByText("Waiting for access")).toBeNull();
    fireEvent.click(sidebar().getByRole("link", { name: /Chat/ }));
    expect(router.push).toHaveBeenCalledWith("/app/chat");
  });

  it.each(["/app", "/app/documents", "/app/channels", "/app/agents", "/app/prompts", "/app/requests", "/app/workspace-chats", "/app/observability"])("shows the holding page instead of %s", async (at) => {
    apiRequest.mockResolvedValue([]);
    open(at, member);
    expect(await screen.findByRole("heading", { name: "Waiting for access" })).toBeInTheDocument();
    expect(screen.getByText(WAITING)).toBeInTheDocument();
    expect(screen.queryByText("page content")).toBeNull();
    expect(navItems()).toEqual(["Chat"]);
  });

  it("sends the routes only administrators have to the overview, where the holding page is", async () => {
    apiRequest.mockResolvedValue([]);
    open("/app/access", member);
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/app"));
    cleanup();
    open("/app/approvals", member);
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/app"));
    cleanup();
    open("/app/datasets", member);
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/app"));
  });

  it("shows the app again, without a reload, when Check again finds a workspace", async () => {
    apiRequest.mockResolvedValueOnce([]);
    open("/app/documents", member);
    const again = await screen.findByRole("button", { name: "Check again" });
    apiRequest.mockResolvedValueOnce([space()]);
    fireEvent.click(again);
    await waitFor(() => expect(screen.getByText("page content")).toBeInTheDocument());
    expect(screen.queryByText("Waiting for access")).toBeNull();
    expect(navItems()).toContain("Documents");
    expect(navItems()).toContain("Channels");
    expect(apiRequest).toHaveBeenCalledTimes(2);
  });

  it("stays on the holding page when Check again still finds nothing", async () => {
    apiRequest.mockResolvedValue([]);
    open("/app/agents", member);
    fireEvent.click(await screen.findByRole("button", { name: "Check again" }));
    await waitFor(() => expect(apiRequest).toHaveBeenCalledTimes(2));
    expect(await screen.findByRole("heading", { name: "Waiting for access" })).toBeInTheDocument();
  });

  it("shows only Chat and a quiet note while the workspaces are being read", () => {
    apiRequest.mockReturnValue(new Promise(() => {}));
    open("/app/documents", member);
    expect(navItems()).toEqual(["Chat"]);
    expect(screen.getByText("Checking your workspace access…")).toBeInTheDocument();
    expect(screen.queryByText("Waiting for access")).toBeNull();
    expect(screen.queryByText("page content")).toBeNull();
  });

  it("shows an error with Retry, only Chat, and no claim of lacking a workspace, when the lookup fails", async () => {
    apiRequest.mockRejectedValueOnce(new ApiError("down", 503));
    open("/app/documents", member);
    expect(await screen.findByRole("button", { name: "Retry" })).toBeInTheDocument();
    expect(navItems()).toEqual(["Chat"]);
    expect(screen.queryByText("Waiting for access")).toBeNull();
    expect(screen.queryByText("page content")).toBeNull();
    apiRequest.mockResolvedValueOnce([space()]);
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.getByText("page content")).toBeInTheDocument());
    expect(navItems()).toContain("Documents");
  });
});

describe("a member who is in a workspace", () => {
  it("has the usual menu and gating, and the page", async () => {
    apiRequest.mockResolvedValue([space(false)]);
    open("/app/documents", member);
    expect(await screen.findByText("page content")).toBeInTheDocument();
    expect(navItems()).toEqual(["Overview", "Chat", "Channels", "Agents", "Prompts", "Documents", "Observability", "My requests"]);
  });

  it("adds Workspace chats for an owner", async () => {
    apiRequest.mockResolvedValue([space(true)]);
    open("/app", member);
    await waitFor(() => expect(navItems()).toContain("Workspace chats"));
    expect(navItems()).not.toContain("Monitoring");
  });
});

describe("an administrator", () => {
  it("sends someone without the analytics permission away from /app/analytics, and shows the page to an administrator who has it", () => {
    open("/app/analytics", admin);
    expect(router.replace).toHaveBeenCalledWith("/app");
    cleanup();
    router.replace.mockReset();
    open("/app/analytics", { ...admin, features: { access_admin: true, usage_admin: true } });
    expect(router.replace).not.toHaveBeenCalled();
    expect(screen.getByText("page content")).toBeInTheDocument();
    expect(navItems()).toContain("Analytics");
  });

  it("has the full menu and the page with no workspaces, and makes no request for it", () => {
    apiRequest.mockResolvedValue([]);
    open("/app/documents", admin);
    expect(screen.getByText("page content")).toBeInTheDocument();
    expect(screen.queryByText("Waiting for access")).toBeNull();
    expect(navItems()).toEqual(expect.arrayContaining(["Overview", "Chat", "Documents", "Eval datasets", "Approvals", "Workspace chats", "Monitoring", "Members", "Access overview"]));
    expect(apiRequest).not.toHaveBeenCalledWith("/projects");
  });
});

describe("the platform supervisor", () => {
  const supervisor: User = {
    workos_id: "user_sup", tenant_id: "org_platform", role: "member",
    features: { documents: false, observability: true, access_admin: false },
    platform: { role: "supervisor", permissions: ["platform:access"] }
  };

  it("sees the platform console alone, asks for no workspaces and is not held on the waiting page", () => {
    open("/app/observability", supervisor);
    expect(navItems()).toEqual(["Usage", "Organizations", "Drift", "Observability"]);
    expect(apiRequest).not.toHaveBeenCalled();
    expect(screen.getByText("page content")).toBeInTheDocument();
    expect(screen.queryByText("Waiting for access")).toBeNull();
  });

  it("may stay on the usage page, and an organization's administrator who types its address is sent to the overview", async () => {
    open("/app/usage", supervisor);
    expect(router.replace).not.toHaveBeenCalled();
    expect(screen.getByText("page content")).toBeInTheDocument();
    cleanup();
    router.replace.mockReset();
    open("/app/usage", { ...admin, features: { access_admin: true, usage_admin: true } });
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/app"));
    expect(screen.queryByText("page content")).toBeNull();
  });

  it("may stay on the organizations page, and an organization's administrator who types its address is sent to the overview", async () => {
    open("/app/organizations", supervisor);
    expect(router.replace).not.toHaveBeenCalled();
    expect(screen.getByText("page content")).toBeInTheDocument();
    cleanup();
    router.replace.mockReset();
    open("/app/organizations", { ...admin, features: { access_admin: true, usage_admin: true } });
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/app"));
    expect(screen.queryByText("page content")).toBeNull();
  });

  it("may stay on the drift page, and an organization's administrator who types its address is sent to the overview", async () => {
    open("/app/drift", supervisor);
    expect(router.replace).not.toHaveBeenCalled();
    expect(screen.getByText("page content")).toBeInTheDocument();
    cleanup();
    router.replace.mockReset();
    open("/app/drift", { ...admin, features: { access_admin: true, usage_admin: true } });
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/app"));
    expect(screen.queryByText("page content")).toBeNull();
  });

  it("is sent to the console from any other page, which has nothing for them", async () => {
    open("/app/documents", supervisor);
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/app/usage"));
    expect(screen.queryByText("page content")).toBeNull();
  });
});
