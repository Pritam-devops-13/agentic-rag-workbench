"use client";

import { Activity, Building2, ChartColumn, ChevronsLeft, ChevronsRight, CircleCheck, Database, Eye, FileText, GitBranch, Inbox, Layers, LineChart, LogOut, Menu, MessageCircle, MessagesSquare, Monitor, PanelLeftClose, ScrollText, Search, Square, User, UserCog, Workflow, X, type LucideIcon } from "lucide-react";
import { useEffect, useRef, useState, useSyncExternalStore, type KeyboardEvent as ReactKeyboardEvent, type MouseEvent as ReactMouseEvent, type PointerEvent as ReactPointerEvent, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { DisplaySizeMenu } from "./display-size-menu";
import { PRODUCT_NAME } from "@/lib/brand";
import type { User as AppUser } from "@/lib/types";

const stillPlease = () => Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)").matches);

export const COLLAPSE_KEY = "sidebar-collapsed";
// Kept in memory only for a browser that refuses to store anything, so the button still works for this visit.
let remembered: boolean | null = null;
const listeners = new Set<() => void>();
function readCollapsed(): boolean {
  try {
    const stored = window.localStorage.getItem(COLLAPSE_KEY);
    remembered = null;
    return stored === "1";
  } catch {
    return remembered ?? false;
  }
}
function writeCollapsed(collapsed: boolean) {
  remembered = collapsed;
  try { window.localStorage.setItem(COLLAPSE_KEY, collapsed ? "1" : "0"); } catch { /* the choice is just not remembered */ }
  listeners.forEach((listener) => listener());
}
function subscribeCollapsed(listener: () => void) {
  listeners.add(listener);
  window.addEventListener("storage", listener);
  return () => { listeners.delete(listener); window.removeEventListener("storage", listener); };
}

export type WorkspaceView = "overview" | "agents" | "prompts" | "datasets" | "chat" | "channels" | "documents" | "observability" | "access" | "access-overview" | "requests" | "approvals" | "workspace-chats" | "monitoring" | "workspaces" | "analytics" | "usage" | "organizations" | "drift";

/** The address of each view: the sidebar links point here, so a right-click can open one in a new tab. */
export const viewRoutes: Record<WorkspaceView, string> = {
  overview: "/app",
  chat: "/app/chat",
  channels: "/app/channels",
  agents: "/app/agents",
  prompts: "/app/prompts",
  datasets: "/app/datasets",
  documents: "/app/documents",
  observability: "/app/observability",
  access: "/app/access",
  "access-overview": "/app/access-overview",
  requests: "/app/requests",
  approvals: "/app/approvals",
  "workspace-chats": "/app/workspace-chats",
  monitoring: "/app/monitoring",
  workspaces: "/app/workspaces",
  analytics: "/app/analytics",
  usage: "/app/usage",
  organizations: "/app/organizations",
  drift: "/app/drift"
};

/** A plain left click is ours (navigate in this tab without a reload); anything else (Ctrl/Cmd/Shift/Alt, middle or right
 *  button, a target) keeps the browser's own behaviour, so "open in a new tab" works. */
function isPlainLeftClick(event: ReactMouseEvent<HTMLAnchorElement>): boolean {
  return !event.defaultPrevented && event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey && (event.currentTarget.target === "" || event.currentTarget.target === "_self");
}

type NavEntry = { view: WorkspaceView; label: string; icon: LucideIcon; badge?: number | null };
type NavSection = { title: string; items: NavEntry[] };

const when = (condition: boolean, entry: NavEntry): NavEntry[] => (condition ? [entry] : []);

export function AppShell({ user, active, onNavigate, onSignOut, pendingApprovals = null, ownsWorkspace = false, chatOnly = false, children }: { user: AppUser; active: WorkspaceView; onNavigate: (view: WorkspaceView) => void; onSignOut: () => Promise<void>; /** How many requests wait for an administrator; null when unknown or not shown. */ pendingApprovals?: number | null; /** Whether the person owns a workspace, which is what lets them read its agent chats (administrators always may). */ ownsWorkspace?: boolean; /** True for someone who is not in a workspace yet: Chat is the only menu entry (plus the brand, header and sign out). */ chatOnly?: boolean; children: ReactNode }) {
  const [mobileOpen, setMobileOpen] = useState(false);
  // Server markup is always expanded; the stored choice applies on the client without a second render pass.
  const collapsed = useSyncExternalStore(subscribeCollapsed, readCollapsed, () => false);
  const [query, setQuery] = useState("");
  const sidebar = useRef<HTMLElement>(null);
  const searchInput = useRef<HTMLInputElement>(null);
  const focusWhenExpanded = useRef(false);

  function toggleCollapsed() { writeCollapsed(!collapsed); }

  function focusSearch() {
    setMobileOpen(true);
    if (collapsed) {
      focusWhenExpanded.current = true;
      writeCollapsed(false);
      return;
    }
    searchInput.current?.focus();
  }
  useEffect(() => {
    if (!collapsed && focusWhenExpanded.current) {
      focusWhenExpanded.current = false;
      searchInput.current?.focus();
    }
  }, [collapsed]);

  useEffect(() => {
    if (chatOnly) return;
    function onKey(event: KeyboardEvent) {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        focusSearch();
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
    // focusSearch reads the current collapsed state, so the listener follows it.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chatOnly, collapsed]);

  // A soft glow under the mouse while it is over the sidebar. It is set straight on the element (two CSS variables and one
  // attribute), so moving the mouse never re-renders the app. Mouse only: a finger has no "hover" to follow.
  function followPointer(event: ReactPointerEvent<HTMLElement>) {
    const element = sidebar.current;
    if (!element || event.pointerType !== "mouse" || stillPlease()) return;
    const box = element.getBoundingClientRect();
    element.style.setProperty("--mx", `${event.clientX - box.left}px`);
    element.style.setProperty("--my", `${event.clientY - box.top}px`);
    element.dataset.pointer = "on";
  }
  function leavePointer() { if (sidebar.current) delete sidebar.current.dataset.pointer; }

  // A short ripple from where a navigation button was pressed: feedback for the press, then gone. Purely decorative, and
  // skipped for anyone who asked for reduced motion.
  function ripple(event: ReactPointerEvent<HTMLElement>) {
    const item = (event.target as HTMLElement).closest<HTMLElement>(".nav-item");
    if (!item || stillPlease()) return;
    const box = item.getBoundingClientRect();
    const size = Math.max(box.width, box.height) * 1.8;
    const dot = document.createElement("span");
    dot.className = "nav-ripple";
    dot.setAttribute("aria-hidden", "true");
    dot.style.cssText = `left:${event.clientX - box.left - size / 2}px;top:${event.clientY - box.top - size / 2}px;width:${size}px;height:${size}px`;
    item.appendChild(dot);
    dot.addEventListener("animationend", () => dot.remove(), { once: true });
  }
  const initials = `${user.first_name?.[0] ?? ""}${user.last_name?.[0] ?? ""}` || user.email?.[0]?.toUpperCase() || "U";

  const admin = user.features?.access_admin === true;
  // The platform supervisor has no workspace: the console is all there is, and it starts with what only they may see.
  const platformSections: NavSection[] = [{ title: "Platform", items: [{ view: "usage", label: "Usage", icon: ChartColumn }, { view: "organizations", label: "Organizations", icon: Building2 }, { view: "drift", label: "Drift", icon: LineChart }, { view: "observability", label: "Observability", icon: Activity }] }];
  const tenantSections: NavSection[] = [
    {
      title: "Workspace",
      items: [
        ...when(!chatOnly, { view: "overview", label: "Overview", icon: Square }),
        { view: "chat", label: "Chat", icon: MessageCircle },
        ...when(!chatOnly, { view: "channels", label: "Channels", icon: MessagesSquare }),
        ...when(!chatOnly && (ownsWorkspace || admin), { view: "workspace-chats", label: "Workspace chats", icon: Eye }),
      ],
    },
    {
      title: "Build",
      items: [
        ...when(!chatOnly, { view: "agents", label: "Agents", icon: GitBranch }),
        ...when(!chatOnly, { view: "prompts", label: "Prompts", icon: ScrollText }),
        ...when(!chatOnly && admin, { view: "datasets", label: "Eval datasets", icon: Database }),
        ...when(!chatOnly && user.features?.documents !== false, { view: "documents", label: "Documents", icon: FileText }),
      ],
    },
    {
      title: "Operate",
      items: [
        ...when(!chatOnly && user.features?.observability !== false, { view: "observability", label: "Observability", icon: Activity }),
        ...when(!chatOnly && admin, { view: "monitoring", label: "Monitoring", icon: Monitor }),
        ...when(!chatOnly && admin, { view: "approvals", label: "Approvals", icon: CircleCheck, badge: pendingApprovals }),
        ...when(!chatOnly && !admin, { view: "requests", label: "My requests", icon: Inbox }),
      ],
    },
    {
      title: "Admin",
      items: [
        ...when(!chatOnly && admin, { view: "access", label: "Members", icon: User }),
        ...when(!chatOnly && admin, { view: "workspaces", label: "Workspaces", icon: Layers }),
        ...when(!chatOnly && admin, { view: "access-overview", label: "Access overview", icon: UserCog }),
        ...when(!chatOnly && user.features?.usage_admin === true, { view: "analytics", label: "Analytics", icon: ChartColumn }),
      ],
    },
  ];
  const sections = user.platform ? platformSections : tenantSections;
  const needle = query.trim().toLowerCase();
  const visible = sections
    .map((section) => ({ ...section, items: needle ? section.items.filter((item) => item.label.toLowerCase().includes(needle)) : section.items }))
    .filter((section) => section.items.length > 0);

  function go(view: WorkspaceView) {
    onNavigate(view);
    setMobileOpen(false);
  }
  function onSearchKey(event: ReactKeyboardEvent<HTMLInputElement>) {
    if (event.key === "Enter") {
      const first = visible[0]?.items[0];
      if (first) { event.preventDefault(); setQuery(""); go(first.view); }
    } else if (event.key === "Escape") {
      setQuery("");
      event.currentTarget.blur();
    }
  }

  return (
    <div className="app-shell" data-collapsed={collapsed ? "true" : undefined}>
      <a className="skip-link" href="#main-content">Skip to content</a>
      <aside ref={sidebar} className={`sidebar ${mobileOpen ? "sidebar--open" : ""}`} data-collapsed={collapsed ? "true" : undefined} aria-label="Primary navigation" onPointerMove={followPointer} onPointerLeave={leavePointer}>
        <div className="brand-lockup">
          <span className="brand-mark"><Workflow size={21} aria-hidden="true" /></span>
          <span><strong>{PRODUCT_NAME}</strong></span>
          <button className="sidebar-close" onClick={() => setMobileOpen(false)} aria-label="Close navigation"><X size={20} /></button>
        </div>
        {!chatOnly && (
          <div className="nav-search" role="search">
            <button type="button" className="nav-search-toggle" aria-label="Search the menu" title="Search the menu" onClick={focusSearch}><Search size={16} aria-hidden="true" /></button>
            <input ref={searchInput} type="text" value={query} onChange={(event) => setQuery(event.target.value)} onKeyDown={onSearchKey} placeholder="Search" aria-label="Search the menu" aria-keyshortcuts="Control+K Meta+K" autoComplete="off" spellCheck={false} />
            <kbd aria-hidden="true">Ctrl K</kbd>
          </div>
        )}
        <nav className="nav-list" aria-label="Main" onPointerDown={ripple}>
          {visible.map((section) => (
            <div className="nav-group" role="group" aria-labelledby={`nav-section-${section.title}`} key={section.title}>
              <span className="nav-label" id={`nav-section-${section.title}`}>{section.title}</span>
              {section.items.map((item) => {
                const Icon = item.icon;
                return (
                  <a key={item.view} href={viewRoutes[item.view]} aria-current={active === item.view ? "page" : undefined} className={`nav-item ${active === item.view ? "nav-item--active" : ""}`} title={collapsed ? item.label : undefined} onClick={(event) => { if (isPlainLeftClick(event)) { event.preventDefault(); go(item.view); } }}>
                    <Icon size={18} aria-hidden="true" /> <span className="nav-text">{item.label}</span>
                    {item.badge ? <>{" "}<small className="nav-count"><span className="nav-count-number">{item.badge}</span>{" "}<span className="sr-only">pending</span></small></> : null}
                  </a>
                );
              })}
            </div>
          ))}
          {visible.length === 0 && <p className="nav-empty" role="status">No matches</p>}
        </nav>
        <button type="button" className="sidebar-collapse" aria-label={collapsed ? "Expand navigation" : "Collapse navigation"} title={collapsed ? "Expand" : undefined} aria-expanded={!collapsed} onClick={toggleCollapsed}>
          {collapsed ? <ChevronsRight size={18} aria-hidden="true" /> : <ChevronsLeft size={18} aria-hidden="true" />}
          <span className="nav-text">Collapse</span>
        </button>
        <div className="sidebar-footer">
          <div className="user-summary">
            <span className="avatar" aria-hidden="true">{initials}</span>
            <span><strong>{user.first_name ? `${user.first_name} ${user.last_name ?? ""}` : user.email ?? "Signed-in user"}</strong><small>{user.role}</small></span>
          </div>
          <Button variant="ghost" onClick={() => void onSignOut()} className="sign-out" title={collapsed ? "Sign out" : undefined}><LogOut className="sign-out-icon" size={16} aria-hidden="true" /><span className="nav-text">Sign out</span></Button>
        </div>
      </aside>
      {mobileOpen && <button className="sidebar-backdrop" onClick={() => setMobileOpen(false)} aria-label="Close navigation" />}
      <div className="workspace">
        <header className="topbar">
          <button className="menu-button" onClick={() => setMobileOpen(true)} aria-label="Open navigation"><Menu size={21} /></button>
          <div className="topbar-context"><PanelLeftClose size={16} aria-hidden="true" /><span>{user.platform ? "Platform" : "Organization workspace"}</span>{active !== "overview" && <><span aria-hidden="true">/</span><strong>{({ chat: "Chat", channels: "Channels", agents: "Agents", prompts: "Prompts", datasets: "Eval datasets", documents: "Documents", observability: "Observability", access: "Members", "access-overview": "Access overview", requests: "My requests", approvals: "Approvals", "workspace-chats": "Workspace chats", monitoring: "Monitoring", workspaces: "Workspaces", analytics: "Analytics", usage: "Usage", organizations: "Organizations", drift: "Drift" })[active]}</strong></>}</div>
          <DisplaySizeMenu />
        </header>
        <main id="main-content" className="main-content">{children}</main>
      </div>
    </div>
  );
}
