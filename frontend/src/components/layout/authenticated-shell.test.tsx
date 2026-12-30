import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { User } from "@/lib/types";

import { AuthenticatedShell } from "./authenticated-shell";

const router = { push: vi.fn(), replace: vi.fn() };
let pathname = "/app";
let user: User | null = null;
vi.mock("next/navigation", () => ({ usePathname: () => pathname, useRouter: () => router }));
let pending: number | null = null;
vi.mock("@/hooks/use-access-requests", () => ({ usePendingApprovals: (enabled: boolean) => (enabled ? pending : null) }));
let owns = false;
vi.mock("@/hooks/use-chat-review", () => ({ useMyWorkspaces: (enabled: boolean) => ({ state: enabled ? { status: "ready", count: 1, owns } : { status: "idle" }, checking: false, retry: vi.fn() }) }));
vi.mock("@/hooks/use-auth", () => ({ useAuth: () => ({ user, loading: false, error: null, retry: vi.fn(), signIn: vi.fn(), signOut: vi.fn() }) }));

const admin: User = { workos_id: "user_1", tenant_id: "org_1", role: "admin", features: { access_admin: true } };
const member: User = { workos_id: "user_2", tenant_id: "org_1", role: "member", features: { access_admin: false } };

function open(at: string, as: User) {
  pathname = at;
  user = as;
  return render(<AuthenticatedShell><p>page content</p></AuthenticatedShell>);
}
const current = () => screen.getAllByRole("link").filter((link) => link.getAttribute("aria-current") === "page").map((link) => link.textContent?.trim());

beforeEach(() => {
  pending = null;
  owns = false;
  router.push.mockReset();
  router.replace.mockReset();
});
afterEach(cleanup);

describe("AuthenticatedShell and the access pages", () => {
  it("marks Members as the open page on its own route", () => {
    open("/app/access", admin);
    expect(current()).toEqual(["Members"]);
  });

  it("marks Access overview, and only it, on its route (which also starts with the other route's path)", () => {
    open("/app/access-overview", admin);
    expect(current()).toEqual(["Access overview"]);
    expect(screen.getByText("page content")).toBeInTheDocument();
  });

  it("goes to the matrix route from the navigation", () => {
    open("/app/access", admin);
    fireEvent.click(screen.getByRole("link", { name: /Access overview/ }));
    expect(router.push).toHaveBeenCalledWith("/app/access-overview");
  });

  it("sends anyone who may not manage people to the overview from either access route, and shows neither entry", () => {
    for (const at of ["/app/access", "/app/access-overview"]) {
      router.replace.mockReset();
      const { unmount } = open(at, member);
      expect(router.replace).toHaveBeenCalledWith("/app");
      expect(screen.queryByText("page content")).toBeNull();
      unmount();
    }
    open("/app", member);
    expect(screen.queryByRole("link", { name: /Access overview/ })).toBeNull();
    expect(screen.queryByRole("link", { name: /Members/ })).toBeNull();
  });
});

describe("AuthenticatedShell and the channels page", () => {
  it("marks Channels, and only it, on its route, for someone who is not an administrator", () => {
    open("/app/channels", member);
    expect(current()).toEqual(["Channels"]);
    expect(screen.getByText("page content")).toBeInTheDocument();
    expect(router.replace).not.toHaveBeenCalled();
  });

  it("keeps Channels marked while a channel is open in the address", () => {
    open("/app/channels/anything", member);
    expect(current()).toEqual(["Channels"]);
  });

  it("does not mix Chat and Channels up", () => {
    open("/app/chat", member);
    expect(current()).toEqual(["Chat"]);
  });

  it("goes to the channels route from the navigation", () => {
    open("/app", member);
    fireEvent.click(screen.getByRole("link", { name: /Channels/ }));
    expect(router.push).toHaveBeenCalledWith("/app/channels");
  });
});

describe("AuthenticatedShell and the agent pages", () => {
  it("keeps Agents the open page on the library, an agent's own page and the new-agent page", () => {
    for (const at of ["/app/agents", "/app/agents/library", "/app/agents/library/billing", "/app/agents/new"]) {
      const { unmount } = open(at, member);
      expect(current(), at).toEqual(["Agents"]);
      expect(screen.getByText("page content")).toBeInTheDocument();
      unmount();
    }
  });
});

describe("AuthenticatedShell and the request pages", () => {
  it("marks My requests, and only it, on its route, for someone who is not an administrator", () => {
    open("/app/requests", member);
    expect(current()).toEqual(["My requests"]);
    expect(screen.getByText("page content")).toBeInTheDocument();
    expect(router.replace).not.toHaveBeenCalled();
  });

  it("marks Workspaces, and only it, on its route, for an administrator", () => {
    open("/app/workspaces", admin);
    expect(current()).toEqual(["Workspaces"]);
    expect(screen.getByText("page content")).toBeInTheDocument();
  });

  it("sends anyone who is not an administrator from the workspaces route to the overview", () => {
    open("/app/workspaces", member);
    expect(router.replace).toHaveBeenCalledWith("/app");
    expect(screen.queryByText("page content")).toBeNull();
  });

  it("marks Approvals, and only it, on its route, for an administrator", () => {
    open("/app/approvals", admin);
    expect(current()).toEqual(["Approvals"]);
    expect(screen.getByText("page content")).toBeInTheDocument();
  });

  it("sends anyone who may not decide requests from the approvals route to the overview", () => {
    open("/app/approvals", member);
    expect(router.replace).toHaveBeenCalledWith("/app");
    expect(screen.queryByText("page content")).toBeNull();
  });

  it("goes to Approvals from the navigation, and shows how many requests are waiting", () => {
    pending = 3;
    open("/app", admin);
    fireEvent.click(screen.getByRole("link", { name: "Approvals 3 pending" }));
    expect(router.push).toHaveBeenCalledWith("/app/approvals");
  });

  it("shows My requests to a member and not to an administrator, who decides requests rather than making them", () => {
    open("/app", member);
    fireEvent.click(screen.getByRole("link", { name: /My requests/ }));
    expect(router.push).toHaveBeenCalledWith("/app/requests");
    cleanup();
    open("/app", admin);
    expect(screen.queryByRole("link", { name: /My requests/ })).toBeNull();
  });
});

describe("AuthenticatedShell and the chat review pages", () => {
  it("marks Workspace chats, and only it, on its route, for an owner", () => {
    owns = true;
    open("/app/workspace-chats", member);
    expect(current()).toEqual(["Workspace chats"]);
    expect(screen.getByText("page content")).toBeInTheDocument();
    expect(router.replace).not.toHaveBeenCalled();
  });

  it("marks Monitoring, and only it, on its route, for an administrator", () => {
    open("/app/monitoring", admin);
    expect(current()).toEqual(["Monitoring"]);
    expect(screen.getByText("page content")).toBeInTheDocument();
  });

  it("sends anyone who is not an administrator from the monitoring route to the overview", () => {
    owns = true;
    open("/app/monitoring", member);
    expect(router.replace).toHaveBeenCalledWith("/app");
    expect(screen.queryByText("page content")).toBeNull();
  });

  it("shows Workspace chats only to an owner or an administrator, and Monitoring only to an administrator", () => {
    open("/app", member);
    expect(screen.queryByRole("link", { name: /Workspace chats/ })).toBeNull();
    expect(screen.queryByRole("link", { name: /Monitoring/ })).toBeNull();
    cleanup();
    owns = true;
    open("/app", member);
    expect(screen.getByRole("link", { name: /Workspace chats/ })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Monitoring/ })).toBeNull();
    cleanup();
    owns = false;
    open("/app", admin);
    expect(screen.getByRole("link", { name: /Workspace chats/ })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Monitoring/ })).toBeInTheDocument();
  });

  it("goes to each route from the navigation", () => {
    open("/app", admin);
    fireEvent.click(screen.getByRole("link", { name: /Workspace chats/ }));
    expect(router.push).toHaveBeenCalledWith("/app/workspace-chats");
    fireEvent.click(screen.getByRole("link", { name: /Monitoring/ }));
    expect(router.push).toHaveBeenCalledWith("/app/monitoring");
  });
});
