import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AppShell, viewRoutes } from "./app-shell";

describe("AppShell", () => {
  afterEach(cleanup);

  it("has no animated or scripted background behind the working screens (the fade behind them is plain CSS)", () => {
    render(<AppShell user={{ workos_id: "user_1", tenant_id: "org_1", role: "admin", email: "ada@example.com" }} active="overview" onNavigate={vi.fn()} onSignOut={vi.fn()}><p>content</p></AppShell>);
    expect(document.querySelector(".app-wash, canvas, .fluid")).toBeNull();
  });

  describe("navigation items are real links", () => {
    const admin = { workos_id: "user_1", tenant_id: "org_1", role: "admin", features: { access_admin: true } };
    const shell = (navigate = vi.fn()) => render(<AppShell active="overview" onNavigate={navigate} onSignOut={vi.fn()} user={admin} ownsWorkspace><p>content</p></AppShell>);

    it("gives every item a real address, so it can be opened in a new tab", () => {
      shell();
      const links = within(screen.getByRole("complementary", { name: "Primary navigation" })).getAllByRole("link").filter((link) => link.classList.contains("nav-item"));
      expect(links.length).toBeGreaterThanOrEqual(10);
      const hrefs = links.map((link) => link.getAttribute("href"));
      expect(hrefs.every((href) => href?.startsWith("/app"))).toBe(true);
      expect(new Set(hrefs).size).toBe(hrefs.length);
      expect(screen.getByRole("link", { name: /Workspaces/ })).toHaveAttribute("href", viewRoutes.workspaces);
      expect(screen.getByRole("link", { name: /Access overview/ })).toHaveAttribute("href", "/app/access-overview");
      expect(screen.getByRole("link", { name: /Overview/ })).toHaveAttribute("href", "/app");
    });

    it("offers Analytics only to someone the server says may read it", () => {
      const withAnalytics = { ...admin, features: { access_admin: true, usage_admin: true } };
      const { rerender } = render(<AppShell active="overview" onNavigate={vi.fn()} onSignOut={vi.fn()} user={withAnalytics}><p>content</p></AppShell>);
      expect(screen.getByRole("link", { name: /Analytics/ })).toHaveAttribute("href", viewRoutes.analytics);
      expect(viewRoutes.analytics).toBe("/app/analytics");

      rerender(<AppShell active="overview" onNavigate={vi.fn()} onSignOut={vi.fn()} user={{ ...admin, features: { access_admin: true, usage_admin: false } }}><p>content</p></AppShell>);
      expect(screen.queryByRole("link", { name: /Analytics/ })).not.toBeInTheDocument();

      rerender(<AppShell active="overview" onNavigate={vi.fn()} onSignOut={vi.fn()} user={{ ...admin, features: { access_admin: true } }}><p>content</p></AppShell>);
      expect(screen.queryByRole("link", { name: /Analytics/ })).not.toBeInTheDocument();
    });

    it("navigates once, in this tab, on a plain left click", () => {
      const navigate = vi.fn();
      shell(navigate);
      const notPrevented = fireEvent.click(screen.getByRole("link", { name: /Agents/ }));
      expect(notPrevented).toBe(false); // the page's own navigation took over from the browser's
      expect(navigate).toHaveBeenCalledTimes(1);
      expect(navigate).toHaveBeenCalledWith("agents");
    });

    it.each([
      ["Ctrl", { ctrlKey: true }],
      ["Cmd", { metaKey: true }],
      ["Shift", { shiftKey: true }],
      ["Alt", { altKey: true }],
      ["middle button", { button: 1 }]
    ])("leaves a %s click to the browser, so the link opens elsewhere", (_name, init) => {
      const navigate = vi.fn();
      shell(navigate);
      const notPrevented = fireEvent.click(screen.getByRole("link", { name: /Agents/ }), init);
      expect(notPrevented).toBe(true);
      expect(navigate).not.toHaveBeenCalled();
    });
  });

  it("switches workspace views without a page reload", () => {
    const navigate = vi.fn();
    render(
      <AppShell
        active="overview"
        onNavigate={navigate}
        onSignOut={vi.fn()}
        user={{ workos_id: "user_1", tenant_id: "org_1", role: "admin", email: "ada@example.com" }}
      >
        <p>Overview content</p>
      </AppShell>
    );
    fireEvent.click(screen.getByRole("link", { name: /Chat/ }));
    expect(navigate).toHaveBeenCalledWith("chat");
  });

  it("has a Prompts entry for everyone, which opens the prompts view", () => {
    const navigate = vi.fn();
    render(
      <AppShell active="overview" onNavigate={navigate} onSignOut={vi.fn()} user={{ workos_id: "user_1", tenant_id: "org_1", role: "member", features: { documents: false } }}>
        <p>content</p>
      </AppShell>
    );
    fireEvent.click(screen.getByRole("link", { name: /Prompts/ }));
    expect(navigate).toHaveBeenCalledWith("prompts");
  });

  it("hides the features the API reports as off for this organization", () => {
    render(
      <AppShell
        active="overview"
        onNavigate={vi.fn()}
        onSignOut={vi.fn()}
        user={{ workos_id: "user_1", tenant_id: "org_1", role: "admin", features: { documents: false, observability: true } }}
      >
        <p>Overview content</p>
      </AppShell>
    );
    expect(screen.queryByRole("link", { name: /Documents/ })).toBeNull();
    expect(screen.getByRole("link", { name: /Observability/ })).toBeTruthy();
  });

  it("shows Members only when the API says the caller may manage people", () => {
    const shell = (features: { access_admin?: boolean } | undefined, navigate = vi.fn()) => (
      <AppShell active="overview" onNavigate={navigate} onSignOut={vi.fn()} user={{ workos_id: "user_1", tenant_id: "org_1", role: "admin", features }}>
        <p>Overview content</p>
      </AppShell>
    );
    const { rerender } = render(shell(undefined));
    expect(screen.queryByRole("link", { name: /Members/ })).toBeNull();
    rerender(shell({ access_admin: false }));
    expect(screen.queryByRole("link", { name: /Members/ })).toBeNull();

    const navigate = vi.fn();
    rerender(shell({ access_admin: true }, navigate));
    fireEvent.click(screen.getByRole("link", { name: /Members/ }));
    expect(navigate).toHaveBeenCalledWith("access");
  });

  it("has My requests for everyone, which opens the requests view", () => {
    const navigate = vi.fn();
    render(
      <AppShell active="overview" onNavigate={navigate} onSignOut={vi.fn()} user={{ workos_id: "user_1", tenant_id: "org_1", role: "member", features: { access_admin: false } }}>
        <p>content</p>
      </AppShell>
    );
    fireEvent.click(screen.getByRole("link", { name: /My requests/ }));
    expect(navigate).toHaveBeenCalledWith("requests");
  });

  it("shows Approvals only when the API says the caller may manage people, with the number waiting", () => {
    const shell = (features: { access_admin?: boolean } | undefined, pending: number | null = null, navigate = vi.fn()) => (
      <AppShell active="overview" onNavigate={navigate} onSignOut={vi.fn()} pendingApprovals={pending} user={{ workos_id: "user_1", tenant_id: "org_1", role: "admin", features }}>
        <p>content</p>
      </AppShell>
    );
    const { rerender } = render(shell(undefined, 4));
    expect(screen.queryByRole("link", { name: /Approvals/ })).toBeNull();
    rerender(shell({ access_admin: false }, 4));
    expect(screen.queryByRole("link", { name: /Approvals/ })).toBeNull();

    const navigate = vi.fn();
    rerender(shell({ access_admin: true }, 0, navigate));
    expect(screen.getByRole("link", { name: "Approvals" })).toBeInTheDocument();
    rerender(shell({ access_admin: true }, 4, navigate));
    fireEvent.click(screen.getByRole("link", { name: "Approvals 4 pending" }));
    expect(navigate).toHaveBeenCalledWith("approvals");
  });

  it("shows Access overview next to Members, for the same people, and opens it", () => {
    const shell = (features: { access_admin?: boolean } | undefined, navigate = vi.fn()) => (
      <AppShell active="overview" onNavigate={navigate} onSignOut={vi.fn()} user={{ workos_id: "user_1", tenant_id: "org_1", role: "admin", features }}>
        <p>Overview content</p>
      </AppShell>
    );
    const { rerender } = render(shell(undefined));
    expect(screen.queryByRole("link", { name: /Access overview/ })).toBeNull();
    rerender(shell({ access_admin: false }));
    expect(screen.queryByRole("link", { name: /Access overview/ })).toBeNull();

    const navigate = vi.fn();
    rerender(shell({ access_admin: true }, navigate));
    const people = screen.getByRole("link", { name: /Members/ });
    const overview = screen.getByRole("link", { name: /Access overview/ });
    const workspaces = screen.getByRole("link", { name: /Workspaces/ });
    expect(people.nextElementSibling).toBe(workspaces);
    expect(workspaces.nextElementSibling).toBe(overview);
    fireEvent.click(overview);
    expect(navigate).toHaveBeenCalledWith("access-overview");
  });

  it("has a Channels entry for everyone, next to Chat, which opens the channels view", () => {
    const navigate = vi.fn();
    render(
      <AppShell active="overview" onNavigate={navigate} onSignOut={vi.fn()} user={{ workos_id: "user_1", tenant_id: "org_1", role: "member", features: { documents: false, observability: false, access_admin: false } }}>
        <p>content</p>
      </AppShell>
    );
    const channels = screen.getByRole("link", { name: /Channels/ });
    expect(screen.getByRole("link", { name: /^Chat/ }).nextElementSibling).toBe(channels);
    fireEvent.click(channels);
    expect(navigate).toHaveBeenCalledWith("channels");
  });

  it("marks Channels as the open page and names it in the top bar", () => {
    render(
      <AppShell active="channels" onNavigate={vi.fn()} onSignOut={vi.fn()} user={{ workos_id: "user_1", tenant_id: "org_1", role: "member" }}>
        <p>content</p>
      </AppShell>
    );
    expect(screen.getByRole("link", { name: /Channels/ })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: /^Chat/ })).not.toHaveAttribute("aria-current");
    expect(screen.getByRole("banner")).toHaveTextContent("Channels");
  });

  it("marks the open page in the navigation and names it in the top bar", () => {
    render(
      <AppShell active="access-overview" onNavigate={vi.fn()} onSignOut={vi.fn()} user={{ workos_id: "user_1", tenant_id: "org_1", role: "admin", features: { access_admin: true } }}>
        <p>content</p>
      </AppShell>
    );
    expect(screen.getByRole("link", { name: /Access overview/ })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: /Members/ })).not.toHaveAttribute("aria-current");
    expect(screen.getByRole("banner")).toHaveTextContent("Access overview");
  });

  describe("chat review entries", () => {
    const shell = (user: { role: string; features?: { access_admin?: boolean } }, ownsWorkspace?: boolean, navigate = vi.fn(), active: "overview" | "workspace-chats" | "monitoring" = "overview") => (
      <AppShell active={active} onNavigate={navigate} onSignOut={vi.fn()} ownsWorkspace={ownsWorkspace} user={{ workos_id: "user_1", tenant_id: "org_1", ...user }}>
        <p>content</p>
      </AppShell>
    );

    it("shows Workspace chats to someone who owns a workspace, and Monitoring to no one but an administrator", () => {
      const navigate = vi.fn();
      render(shell({ role: "member", features: { access_admin: false } }, true, navigate));
      expect(screen.queryByRole("link", { name: /Monitoring/ })).toBeNull();
      fireEvent.click(screen.getByRole("link", { name: /Workspace chats/ }));
      expect(navigate).toHaveBeenCalledWith("workspace-chats");
    });

    it("shows neither to someone who owns no workspace and is not an administrator", () => {
      render(shell({ role: "member", features: { access_admin: false } }, false));
      expect(screen.queryByRole("link", { name: /Workspace chats/ })).toBeNull();
      expect(screen.queryByRole("link", { name: /Monitoring/ })).toBeNull();
      cleanup();
      render(shell({ role: "member" }));
      expect(screen.queryByRole("link", { name: /Workspace chats/ })).toBeNull();
      expect(screen.queryByRole("link", { name: /Monitoring/ })).toBeNull();
    });

    it("shows both to an administrator, whether or not they own a workspace, and opens each", () => {
      const navigate = vi.fn();
      render(shell({ role: "admin", features: { access_admin: true } }, false, navigate));
      fireEvent.click(screen.getByRole("link", { name: /Workspace chats/ }));
      expect(navigate).toHaveBeenLastCalledWith("workspace-chats");
      fireEvent.click(screen.getByRole("link", { name: /Monitoring/ }));
      expect(navigate).toHaveBeenLastCalledWith("monitoring");
    });

    it("has them in the navigation that opens on a phone, which closes when one is chosen", () => {
      const navigate = vi.fn();
      render(shell({ role: "admin", features: { access_admin: true } }, false, navigate));
      const aside = screen.getByRole("complementary", { name: "Primary navigation" });
      fireEvent.click(screen.getByRole("button", { name: "Open navigation" }));
      expect(aside).toHaveClass("sidebar--open");
      expect(within(aside).getByRole("link", { name: /Workspace chats/ })).toBeInTheDocument();
      expect(within(aside).getByRole("link", { name: /Monitoring/ })).toBeInTheDocument();
      fireEvent.click(within(aside).getByRole("link", { name: /Monitoring/ }));
      expect(navigate).toHaveBeenCalledWith("monitoring");
      expect(aside).not.toHaveClass("sidebar--open");
    });

    it("has Workspace chats in the phone navigation for an owner", () => {
      render(shell({ role: "member", features: { access_admin: false } }, true));
      fireEvent.click(screen.getByRole("button", { name: "Open navigation" }));
      expect(within(screen.getByRole("complementary", { name: "Primary navigation" })).getByRole("link", { name: /Workspace chats/ })).toBeInTheDocument();
    });

    it("marks the open page and names it in the top bar", () => {
      render(shell({ role: "admin", features: { access_admin: true } }, false, vi.fn(), "monitoring"));
      expect(screen.getByRole("link", { name: /Monitoring/ })).toHaveAttribute("aria-current", "page");
      expect(screen.getByRole("link", { name: /Workspace chats/ })).not.toHaveAttribute("aria-current");
      expect(screen.getByRole("banner")).toHaveTextContent("Monitoring");
      cleanup();
      render(shell({ role: "member" }, true, vi.fn(), "workspace-chats"));
      expect(screen.getByRole("link", { name: /Workspace chats/ })).toHaveAttribute("aria-current", "page");
      expect(screen.getByRole("banner")).toHaveTextContent("Workspace chats");
    });
  });

  describe("sidebar polish", () => {
    const shell = (onNavigate = vi.fn()) => {
      render(<AppShell user={{ workos_id: "user_1", tenant_id: "org_1", role: "admin", email: "ada@example.com" }} active="overview" onNavigate={onNavigate} onSignOut={vi.fn()}><p>content</p></AppShell>);
      return { onNavigate, aside: screen.getByRole("complementary", { name: "Primary navigation" }) };
    };
    const motion = (reduced: boolean) => vi.stubGlobal("matchMedia", vi.fn(() => ({ matches: reduced, addEventListener: vi.fn(), removeEventListener: vi.fn() })));
    afterEach(() => vi.unstubAllGlobals());

    it("ripples from the press point on a navigation button, then removes itself, and still navigates", () => {
      motion(false);
      const { onNavigate } = shell();
      const button = screen.getByRole("link", { name: /Chat/ });
      fireEvent.pointerDown(button, { clientX: 30, clientY: 12, pointerType: "mouse" });
      const dot = button.querySelector(".nav-ripple");
      expect(dot).not.toBeNull();
      expect(dot).toHaveAttribute("aria-hidden", "true");
      fireEvent.animationEnd(dot!);
      expect(button.querySelector(".nav-ripple")).toBeNull();
      fireEvent.click(button);
      expect(onNavigate).toHaveBeenCalledWith("chat");
    });

    it("does not ripple on anything that is not a navigation button, or for reduced motion", () => {
      motion(false);
      shell();
      fireEvent.pointerDown(screen.getByText("Workspace"), { clientX: 5, clientY: 5, pointerType: "mouse" });
      expect(document.querySelector(".nav-ripple")).toBeNull();
      cleanup();
      motion(true);
      shell();
      fireEvent.pointerDown(screen.getByRole("link", { name: /Chat/ }), { clientX: 30, clientY: 12, pointerType: "mouse" });
      expect(document.querySelector(".nav-ripple")).toBeNull();
    });

    it("follows the mouse with a glow while it is over the sidebar, and lets go when it leaves", () => {
      motion(false);
      const { aside } = shell();
      fireEvent.pointerMove(aside, { clientX: 90, clientY: 140, pointerType: "mouse" });
      expect(aside.dataset.pointer).toBe("on");
      expect(aside.style.getPropertyValue("--mx")).toBe("90px");
      expect(aside.style.getPropertyValue("--my")).toBe("140px");
      fireEvent.pointerLeave(aside);
      expect(aside.dataset.pointer).toBeUndefined();
    });

    it("does not follow a finger, or anyone who asked for reduced motion", () => {
      motion(false);
      const { aside } = shell();
      fireEvent.pointerMove(aside, { clientX: 90, clientY: 140, pointerType: "touch" });
      expect(aside.dataset.pointer).toBeUndefined();
      cleanup();
      motion(true);
      const again = shell().aside;
      fireEvent.pointerMove(again, { clientX: 90, clientY: 140, pointerType: "mouse" });
      expect(again.dataset.pointer).toBeUndefined();
    });
  });
});

describe("AppShell for someone who is not in a workspace yet", () => {
  afterEach(cleanup);
  const shell = (navigate = vi.fn()) => render(
    <AppShell chatOnly active="chat" onNavigate={navigate} onSignOut={vi.fn()} ownsWorkspace user={{ workos_id: "user_2", tenant_id: "org_1", role: "member", features: { access_admin: false } }}>
      <p>content</p>
    </AppShell>
  );
  const items = () => within(screen.getByRole("complementary", { name: "Primary navigation" })).getAllByRole("link").filter((b) => b.classList.contains("nav-item")).map((b) => b.textContent?.trim());

  it("offers Chat and no other entry, in the sidebar and in the opened menu, and keeps sign out", () => {
    const navigate = vi.fn();
    shell(navigate);
    expect(items()).toEqual(["Chat"]);
    fireEvent.click(screen.getByRole("button", { name: "Open navigation" }));
    expect(items()).toEqual(["Chat"]);
    expect(screen.getByRole("button", { name: "Sign out" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("link", { name: /Chat/ }));
    expect(navigate).toHaveBeenCalledWith("chat");
  });

  it("is the full menu when it is not set", () => {
    render(<AppShell active="chat" onNavigate={vi.fn()} onSignOut={vi.fn()} user={{ workos_id: "user_1", tenant_id: "org_1", role: "member" }}><p>content</p></AppShell>);
    expect(items().length).toBeGreaterThan(5);
  });
});

describe("AppShell sidebar sections, search and collapse", () => {
  const admin = { workos_id: "u1", tenant_id: "org_1", role: "admin", email: "ada@example.com", first_name: "Ada", last_name: "Lovelace", features: { access_admin: true } } as const;
  const member = { workos_id: "u2", tenant_id: "org_1", role: "member", email: "bo@example.com" } as const;
  const shell = (user: object, props: Record<string, unknown> = {}, navigate = vi.fn()) => (
    <AppShell active="overview" onNavigate={navigate} onSignOut={vi.fn()} user={user as never} {...props}><p>content</p></AppShell>
  );
  const groups = () => screen.getAllByRole("group").map((group) => [group.querySelector(".nav-label")?.textContent, [...group.querySelectorAll(".nav-item")].map((item) => item.textContent?.trim())]);

  afterEach(() => { cleanup(); window.localStorage.clear(); vi.restoreAllMocks(); });

  it("groups the items under Workspace, Build, Operate and Admin for an administrator", () => {
    render(shell(admin, { pendingApprovals: 3 }));
    expect(groups()).toEqual([
      ["Workspace", ["Overview", "Chat", "Channels", "Workspace chats"]],
      ["Build", ["Agents", "Prompts", "Documents"]],
      ["Operate", ["Observability", "Monitoring", "Approvals 3 pending"]],
      ["Admin", ["Members", "Workspaces", "Access overview"]],
    ]);
  });

  it("shows Workspaces to administrators only, in the Admin section", () => {
    const { unmount } = render(shell(member));
    expect(screen.queryByRole("link", { name: "Workspaces" })).toBeNull();
    unmount();
    render(shell(admin));
    expect(screen.getByRole("link", { name: "Workspaces" })).toBeTruthy();
  });

  it("leaves out a section that has nothing in it, and My requests for administrators only", () => {
    render(shell(member));
    expect(groups().map(([title]) => title)).toEqual(["Workspace", "Build", "Operate"]);
    expect(screen.getByRole("link", { name: "My requests" })).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Members" })).toBeNull();
    cleanup();
    render(shell(member, { chatOnly: true }));
    expect(groups()).toEqual([["Workspace", ["Chat"]]]);
    expect(screen.queryByRole("search")).toBeNull();
  });

  it("filters the menu as you type, hides empty sections and says when nothing matches", () => {
    render(shell(admin));
    const box = screen.getByRole("textbox", { name: "Search the menu" });
    fireEvent.change(box, { target: { value: "ACCESS" } });
    expect(groups()).toEqual([["Admin", ["Access overview"]]]);
    fireEvent.change(box, { target: { value: "zzz" } });
    expect(screen.getByRole("status").textContent).toBe("No matches");
    expect(screen.queryAllByRole("group")).toHaveLength(0);
  });

  it("opens the first match on Enter and clears and leaves the box on Escape", () => {
    const navigate = vi.fn();
    render(shell(admin, {}, navigate));
    const box = screen.getByRole("textbox", { name: "Search the menu" }) as HTMLInputElement;
    fireEvent.change(box, { target: { value: "prom" } });
    fireEvent.keyDown(box, { key: "Enter" });
    expect(navigate).toHaveBeenCalledWith("prompts");
    expect(box.value).toBe("");
    box.focus();
    fireEvent.change(box, { target: { value: "chat" } });
    fireEvent.keyDown(box, { key: "Escape" });
    expect(box.value).toBe("");
    expect(document.activeElement).not.toBe(box);
    expect(box.getAttribute("aria-keyshortcuts")).toContain("Control+K");
  });

  it("focuses the search box on Ctrl+K and on Cmd+K", () => {
    render(shell(admin));
    const box = screen.getByRole("textbox", { name: "Search the menu" });
    expect(fireEvent.keyDown(window, { key: "k", ctrlKey: true })).toBe(false);
    expect(document.activeElement).toBe(box);
    (box as HTMLInputElement).blur();
    fireEvent.keyDown(window, { key: "K", metaKey: true });
    expect(document.activeElement).toBe(box);
  });

  it("collapses to icons, keeps every button's name, and remembers the choice", () => {
    const { container } = render(shell(admin, { pendingApprovals: 2 }));
    const aside = container.querySelector("aside")!;
    expect(aside.dataset.collapsed).toBeUndefined();
    fireEvent.click(screen.getByRole("button", { name: "Collapse navigation" }));
    expect(aside.dataset.collapsed).toBe("true");
    expect(container.querySelector(".app-shell")!.getAttribute("data-collapsed")).toBe("true");
    expect(window.localStorage.getItem("sidebar-collapsed")).toBe("1");
    const chat = screen.getByRole("link", { name: "Chat" });
    expect(chat.getAttribute("title")).toBe("Chat");
    expect(screen.getByRole("link", { name: "Approvals 2 pending" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Sign out" })).toBeTruthy();
    cleanup();
    const again = render(shell(admin));
    expect(again.container.querySelector("aside")!.getAttribute("data-collapsed")).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: "Expand navigation" }));
    expect(window.localStorage.getItem("sidebar-collapsed")).toBe("0");
    expect(again.container.querySelector("aside")!.getAttribute("data-collapsed")).toBeNull();
  });

  it("expands and focuses the search box when its icon is pressed while collapsed", () => {
    window.localStorage.setItem("sidebar-collapsed", "1");
    const { container } = render(shell(admin));
    fireEvent.click(screen.getByRole("button", { name: "Search the menu" }));
    expect(container.querySelector("aside")!.getAttribute("data-collapsed")).toBeNull();
    expect(document.activeElement).toBe(screen.getByRole("textbox", { name: "Search the menu" }));
  });

  it("still works when the browser refuses to store anything", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("blocked"); });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("blocked"); });
    const { container } = render(shell(admin));
    fireEvent.click(screen.getByRole("button", { name: "Collapse navigation" }));
    expect(container.querySelector("aside")!.getAttribute("data-collapsed")).toBe("true");
  });
});

describe("AppShell for the platform supervisor", () => {
  afterEach(cleanup);

  it("lists Usage, Organizations and Observability only, and says Platform instead of an organization workspace", () => {
    const supervisor = { workos_id: "user_sup", tenant_id: "org_platform", role: "member", features: { observability: true }, platform: { role: "supervisor", permissions: [] } };
    render(<AppShell active="observability" onNavigate={vi.fn()} onSignOut={vi.fn()} user={supervisor}><p>content</p></AppShell>);
    const links = within(screen.getByRole("complementary", { name: "Primary navigation" })).getAllByRole("link").filter((link) => link.classList.contains("nav-item"));
    expect(links.map((link) => link.textContent?.trim())).toEqual(["Usage", "Organizations", "Observability"]);
    expect(screen.queryByText("Organization workspace")).toBeNull();
    expect(screen.getAllByText("Platform").length).toBeGreaterThan(0);
  });
});
