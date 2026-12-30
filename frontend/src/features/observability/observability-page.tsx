"use client";

import { ArrowRight, BellRing, Database, ExternalLink, FlaskConical, Gauge, Rabbit, RefreshCw } from "lucide-react";

import { useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { PageHeading } from "@/components/ui/page-heading";
import { apiRequest } from "@/lib/api";
import { consoleUrl } from "@/lib/consoles";
import type { Health } from "@/lib/types";

const services = [
  { name: "MLflow", description: "Traces, experiments, evaluations, and gateway activity.", key: "mlflow", icon: FlaskConical, tone: "green" },
  { name: "SeaweedFS", description: "Browse the filer UI and inspect stored document originals.", key: "seaweedfs", icon: Database, tone: "blue" },
  { name: "RabbitMQ", description: "Job queues: messages waiting, consumers, and dead letters.", key: "rabbitmq", icon: Rabbit, tone: "rust" },
  { name: "Grafana", description: "Dashboards for traffic, errors, latency, resources, and dependencies.", key: "grafana", icon: Gauge, tone: "orange" },
  { name: "Alertmanager", description: "Review active alerts and notification routing state.", key: "alertmanager", icon: BellRing, tone: "violet" }
] as const;

const groups = [
  { title: "Models and agents", description: "Traces and experiments for chats and agent runs.", names: ["MLflow"] },
  { title: "Platform health", description: "Metrics and alerts across the platform.", names: ["Grafana", "Alertmanager"] },
  { title: "Infrastructure", description: "Queues and file storage behind your documents.", names: ["RabbitMQ", "SeaweedFS"] }
];

export default function ObservabilityPage() {
  const [health, setHealth] = useState<Health | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const refresh = useCallback(async () => {
    setLoading(true); setError(null);
    try { setHealth(await apiRequest<Health>("/health")); }
    catch (caught) { setHealth(null); setError(caught instanceof Error ? caught.message : "Service status is unavailable."); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { queueMicrotask(() => void refresh()); }, [refresh]);
  return <div className="page-stack">
    <PageHeading title="Observability" description="Open the dashboards and consoles for your local AI platform." actions={<Button variant="secondary" disabled={loading} onClick={() => void refresh()} icon={<RefreshCw className={loading ? "spin" : ""} size={16} />}>Refresh</Button>} />
    {error && <Notice tone="error">{`${error} You can still open each console.`}</Notice>}
    {groups.map((group) => <section className="operations-group" key={group.title} aria-label={group.title}>
      <header className="operations-group__head"><h2>{group.title}</h2><p>{group.description}</p></header>
      <div className="observability-grid">{services.filter((service) => group.names.includes(service.name)).map(({ name, description, key, icon: Icon, tone }) => { if (key === "alertmanager") return <div className={`observability-card observability-card--${tone} observability-card--soon`} aria-disabled="true" key={name}>
        <span className={`observability-card__icon observability-card__icon--${tone}`}><Icon size={23} aria-hidden="true" /></span>
        <span className="observability-card__copy"><strong>{name}</strong><span>{description}</span><span className="observability-card__soon">Coming soon</span></span>
      </div>;
      const href = consoleUrl(key); return <a className={`observability-card observability-card--${tone}`} href={href} target="_blank" rel="noreferrer" key={name}>
        <span className={`observability-card__icon observability-card__icon--${tone}`}><Icon size={23} aria-hidden="true" /></span>
        <span className="observability-card__copy"><strong>{name}</strong><span>{description}</span>{name === "MLflow" && <small className="operations-status">{loading ? "Checking…" : health ? health.mlflow_reachable ? "Reachable" : "Unreachable" : "Status unavailable"}</small>}<code className="observability-card__host">{new URL(href).host}</code><span className="observability-card__open">Open console <ArrowRight size={15} aria-hidden="true" /></span></span>
        <ExternalLink size={18} aria-hidden="true" />
      </a>; })}</div>
    </section>)}
    <p className="operations-note">Review queue health in RabbitMQ. Alerts in Alertmanager are coming soon.</p>
  </div>;
}
