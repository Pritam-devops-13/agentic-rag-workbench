"use client";

import { Gauge, ScanSearch, ShieldCheck, UserRoundX } from "lucide-react";
import type { ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { useAgentGuardrails } from "@/hooks/use-agent-guardrails";
import { limitLabel, MODE_LABEL, MODE_NOTE, type AgentGuardrails } from "@/lib/agent-guardrails";

/** The guardrails every agent runs under, read-only (read when the tab is opened). They are the organization's policy (set by the platform), not an agent's own
 *  setting, so the tab only explains them. */
export function GuardrailsSection() {
  const { state, retry } = useAgentGuardrails(true);
  return (
    <div className="agent-section guardrails">
      <div>
        <h2 className="studio-section">Guardrails</h2>
        <p className="studio-section__hint">What is checked before a model is asked, and what is cleaned from what it writes.</p>
      </div>
      {state.status === "loading" && (
        <div className="guardrail-grid" role="status" aria-label="Loading guardrails">
          {[0, 1, 2, 3].map((n) => <div className="guardrail-card" key={n}><Skeleton className="skeleton--short" /><Skeleton /><Skeleton /></div>)}
        </div>
      )}
      {state.status === "error" && (
        <div className="guardrail-empty" role="alert"><p>{state.message}</p><Button type="button" variant="secondary" onClick={retry}>Retry</Button></div>
      )}
      {state.status === "missing" && (
        <div className="guardrail-empty" role="status"><p>This server does not report its guardrails. They still apply to every question and answer.</p></div>
      )}
      {state.status === "ready" && <GuardrailCards guardrails={state.guardrails} />}
      <p className="guardrail-note muted">These guardrails apply to every agent and cannot be switched off per agent.</p>
    </div>
  );
}

function Card({ icon, title, chip, children }: { icon: ReactNode; title: string; chip?: ReactNode; children: ReactNode }) {
  return (
    <section className="guardrail-card" aria-label={title}>
      <header><span className="guardrail-card__icon" aria-hidden="true">{icon}</span><h3>{title}</h3>{chip}</header>
      {children}
    </section>
  );
}

function GuardrailCards({ guardrails }: { guardrails: AgentGuardrails }) {
  const off = guardrails.mode === "off";
  return (
    <div className="guardrail-grid">
      <Card icon={<ShieldCheck size={18} />} title="Status" chip={<span className={`guardrail-chip guardrail-chip--${guardrails.mode}`}>{MODE_LABEL[guardrails.mode]}</span>}>
        <p className="muted">{MODE_NOTE[guardrails.mode]}</p>
      </Card>
      <Card icon={<ScanSearch size={18} />} title="Input checks" chip={<span className={`guardrail-chip guardrail-chip--${guardrails.mode}`}>{MODE_LABEL[guardrails.mode]}</span>}>
        {guardrails.inputChecks.length ? (
          <ul className="guardrail-list">{guardrails.inputChecks.map((check) => <li key={check.key}><strong>{check.label}</strong>{check.description && <small className="muted">{check.description}</small>}</li>)}</ul>
        ) : <p className="muted">No input checks are reported.</p>}
      </Card>
      <Card icon={<UserRoundX size={18} />} title="Output" chip={<span className={`guardrail-chip guardrail-chip--${off || guardrails.outputPii === "allow" ? "off" : guardrails.mode}`}>{guardrails.outputPii === "allow" ? "Allowed" : MODE_LABEL[guardrails.mode]}</span>}>
        {guardrails.outputPii === "allow" ? (
          <p className="muted">Personal data and secrets in an answer are shown as they are.</p>
        ) : (
          <>
            <p className="muted">Personal data and secrets are replaced by a placeholder in what is shown, saved and cached:</p>
            <ul className="guardrail-tags">{guardrails.outputRedacts.map((label) => <li key={label}>{label}</li>)}</ul>
          </>
        )}
      </Card>
      <Card icon={<Gauge size={18} />} title="Limits">
        <dl className="guardrail-limits">
          <div><dt>Daily tokens per person</dt><dd>{limitLabel(guardrails.dailyTokenBudget, "tokens")}</dd></div>
          <div><dt>Organization daily tokens</dt><dd>{limitLabel(guardrails.tenantDailyTokenQuota, "tokens")}</dd></div>
          <div><dt>Organization requests per minute</dt><dd>{limitLabel(guardrails.tenantRequestsPerMinute, "requests")}</dd></div>
        </dl>
      </Card>
    </div>
  );
}
