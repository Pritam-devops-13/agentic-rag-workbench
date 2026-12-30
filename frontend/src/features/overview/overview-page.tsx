"use client";

import { ArrowRight, ChevronDown, FileText, History, Layers, MessageSquare, MoonStar, ShieldCheck, Sun, Sunrise, Sunset } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import type { WorkspaceView } from "@/components/layout/app-shell";
import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { apiRequest } from "@/lib/api";
import { formatRelative } from "@/lib/format";
import type { Conversation, DocumentRecord, User } from "@/lib/types";

import { ArchitectureDiagram } from "./architecture-diagram";
import { AccessFlowDiagram } from "./access-flow-diagram";
import { CLOCK_ZONES, clockParts, readZone, saveZone, type ClockZone } from "@/lib/clock-zones";
import { CollapsibleCard } from "./collapsible-card";

const RECENT_LIMIT = 5;

/** "Good morning" until noon, "Good afternoon" until 5 pm, "Good evening" after, by the clock of the person's own device. */
export type PartOfDay = "sunrise" | "day" | "sunset" | "night";

/** Which sky to show: sunrise 5-7, day 8-16, sunset 17-19, night 20-4, by the device's clock. */
export function partOfDay(date: Date): PartOfDay {
  const hour = date.getHours();
  if (hour >= 5 && hour < 8) return "sunrise";
  if (hour >= 8 && hour < 17) return "day";
  if (hour >= 17 && hour < 20) return "sunset";
  return "night";
}

const SKY = { sunrise: { Icon: Sunrise, label: "Sunrise" }, day: { Icon: Sun, label: "Daytime" }, sunset: { Icon: Sunset, label: "Sunset" }, night: { Icon: MoonStar, label: "Night" } } as const;

export function greetingFor(date: Date): string {
  const hour = date.getHours();
  if (hour >= 5 && hour < 12) return "Good morning";
  if (hour >= 12 && hour < 17) return "Good afternoon";
  return "Good evening";
}

type Activity =
  | { kind: "conversation"; id: string; title: string; at: string }
  | { kind: "document"; id: string; title: string; at: string; published: boolean };

/** The newest conversations and documents together, newest first. */
export function mergeActivity(conversations: Conversation[], documents: DocumentRecord[]): Activity[] {
  const items: Activity[] = [
    ...conversations.map((c): Activity => ({ kind: "conversation", id: c.id, title: c.title, at: c.updated_at })),
    ...documents.map((d): Activity => ({ kind: "document", id: d.document_id, title: d.filename, at: d.updated_at ?? d.created_at, published: d.published_version !== null }))
  ];
  return items.sort((a, b) => b.at.localeCompare(a.at)).slice(0, RECENT_LIMIT);
}

export default function OverviewPage({ user, onNavigate }: { user: User; onNavigate: (view: WorkspaceView, resourceId?: string) => void }) {
  const [activityError, setActivityError] = useState<string | null>(null);
  const [activity, setActivity] = useState<Activity[] | null>(null);
  const [activityOpened, setActivityOpened] = useState(false);
  // Read on the device after mounting, so the server-rendered page and the first browser render agree.
  const [greeting, setGreeting] = useState("Good to see you");
  const [sky, setSky] = useState<PartOfDay | null>(null);
  const [now, setNow] = useState<Date | null>(null);
  const [zone, setZone] = useState<ClockZone>(CLOCK_ZONES[0]);
  const [zoneMenu, setZoneMenu] = useState(false);
  const zoneRoot = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!zoneMenu) return;
    const outside = (event: MouseEvent) => { if (!zoneRoot.current?.contains(event.target as Node)) setZoneMenu(false); };
    document.addEventListener("mousedown", outside);
    return () => document.removeEventListener("mousedown", outside);
  }, [zoneMenu]);
  useEffect(() => { queueMicrotask(() => { const start = new Date(); setGreeting(greetingFor(start)); setSky(partOfDay(start)); setNow(start); setZone(readZone()); });
    // Twice a minute keeps the minutes right without busy work; the greeting and sky follow the hour.
    const timer = window.setInterval(() => { const tick = new Date(); setNow(tick); setGreeting(greetingFor(tick)); setSky(partOfDay(tick)); }, 30_000);
    return () => window.clearInterval(timer);
  }, []);
  const showDocuments = user.features?.documents !== false;

  // Recent activity is a convenience: each source may fail (sharing off, storage down) without hiding the page.
  // Loaded once, the first time the card is opened, so the overview does not call these lists on every visit.
  useEffect(() => {
    if (!activityOpened) return;
    let cancelled = false;
    void (async () => {
      const [conversations, documents] = await Promise.allSettled([
        apiRequest<Conversation[]>("/conversations?scope=mine"),
        showDocuments ? apiRequest<DocumentRecord[]>("/rag/documents") : Promise.resolve([] as DocumentRecord[])
      ]);
      if (!cancelled) {
        setActivity(mergeActivity(conversations.status === "fulfilled" ? conversations.value : [], documents.status === "fulfilled" ? documents.value : []));
        setActivityError(conversations.status === "rejected" || documents.status === "rejected" ? "Some recent activity could not be loaded. Open Chat or Documents to retry." : null);
      }
    })();
    return () => { cancelled = true; };
  }, [activityOpened, showDocuments]);

  return <div className="page-stack">
    <header className="page-heading">
      <div className="greeting">{sky && <span className={`greeting-sky greeting-sky--${sky}`} role="img" aria-label={SKY[sky].label} title={SKY[sky].label}>{(() => { const { Icon } = SKY[sky]; return <Icon size={26} aria-hidden="true" />; })()}</span>}<div><h1>{greeting}{user.first_name ? `, ${user.first_name}` : ""}</h1><p>Chat with your models, explore your documents, and review activity.</p></div></div>
      {now && (() => { const clock = clockParts(now, zone); return <div className="overview-clock" role="group" aria-label={`${clock.weekday} ${clock.day}, ${clock.time} ${clock.period}`}>
        <div className="overview-clock__time">
          <div className="overview-clock__zone" ref={zoneRoot} onKeyDown={(event) => { if (event.key === "Escape") setZoneMenu(false); }}>
            <button type="button" className="overview-clock__zone-button" aria-haspopup="menu" aria-expanded={zoneMenu} onClick={() => setZoneMenu(!zoneMenu)}>{zone.id === "local" ? "Local time" : zone.label.split(" (")[0]} · {clock.zoneName}<ChevronDown size={13} aria-hidden="true" /></button>
            {zoneMenu && <div className="overview-clock__menu" role="menu" aria-label="Time zone">
              {CLOCK_ZONES.map((item) => <button key={item.id} type="button" role="menuitemradio" aria-checked={item.id === zone.id} className={item.id === zone.id ? "is-active" : ""} onClick={() => { setZone(item); saveZone(item); setZoneMenu(false); }}>{item.label}</button>)}
            </div>}
          </div>
          <strong>{clock.time}{clock.period && <span>{clock.period}</span>}</strong>
        </div>
        <div className="overview-clock__date"><strong>{clock.weekday}</strong><small>{clock.day}</small></div>
      </div>; })()}
    </header>
    <section className="quick-grid">
      <div className="quick-card quick-card--primary"><span className="quick-icon"><MessageSquare size={22} /></span><span><strong>Chat with your model</strong><p>Start a conversation with your workspace&apos;s AI models.</p><Button onClick={() => onNavigate("chat")} icon={<ArrowRight size={15} />}>Start chat</Button></span></div>
      {showDocuments && <div className="quick-card"><span className="quick-icon quick-icon--blue"><FileText size={22} /></span><span><strong>Ask your documents</strong><p>Find answers grounded in your uploaded files, with source citations.</p><Button variant="secondary" onClick={() => onNavigate("documents")} icon={<ArrowRight size={15} />}>Open documents</Button></span></div>}
    </section>
    <CollapsibleCard className="activity-card" title="Recent activity" subtitle="Your latest conversations and documents" icon={<History size={18} />} onOpen={() => setActivityOpened(true)}>
      <div className="activity-body">
        {activityError && <Notice tone="error">{activityError}</Notice>}
        <div className="activity-list">
          {activity === null && <p className="activity-empty">Loading recent activity…</p>}
          {activity?.length === 0 && !activityError && <p className="activity-empty">Nothing yet. Start a chat{showDocuments ? " or upload a document" : ""} and it will show up here.</p>}
          {activity?.map((item) => <div className="activity-row" key={`${item.kind}-${item.id}`}>
            <span className={`activity-icon activity-icon--${item.kind}`}>{item.kind === "conversation" ? <MessageSquare size={20} /> : <FileText size={20} />}</span>
            <span className="activity-text"><strong>{item.title}</strong><small>{item.kind === "conversation" ? "Conversation" : "Document"} · {formatRelative(item.at)}{item.kind === "document" && <span className={`activity-badge ${item.published ? "activity-badge--ok" : ""}`}>{item.published ? "Published" : "Draft"}</span>}</small></span>
            <Button variant="secondary" className="activity-action" onClick={() => onNavigate(item.kind === "conversation" ? "chat" : "documents", item.id)} icon={<ArrowRight size={15} />}>{item.kind === "conversation" ? "Resume" : "Open"}</Button>
          </div>)}
        </div>
      </div>
    </CollapsibleCard>
    <CollapsibleCard title="Workspace architecture" subtitle="How the platform's services connect" icon={<Layers size={18} />}>
      <ArchitectureDiagram />
    </CollapsibleCard>
    <CollapsibleCard title="Organizations, workspaces and access" subtitle="How people, groups and roles connect" icon={<ShieldCheck size={18} />}>
      <AccessFlowDiagram />
    </CollapsibleCard>
  </div>;
}
