"use client";

import { LoaderCircle, Send } from "lucide-react";
import { useId, useState } from "react";

import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { useSubmitRequest, useWorkspaceAgents, useWorkspaceMembers } from "@/hooks/use-access-requests";
import {
  AGENT_NAME_MAX,
  AGENT_NAME_MIN,
  KINDS,
  KIND_LABELS,
  PURPOSE_MAX,
  PURPOSE_MIN,
  REASON_MAX,
  REASON_MIN,
  draftProblems,
  emptyDraft,
  memberLabel,
  removablePeople,
  type AccessRequest,
  type DraftField,
  type RequestDraft,
  type RequestKind
} from "@/lib/access-requests";
import type { Workspace } from "@/lib/channels";

type Props = {
  /** Only workspaces the caller owns (the page filters them). */
  workspaces: Workspace[];
  onSubmitted: (request: AccessRequest) => void;
};

/** Ask an administrator for something: add or remove a person, or create or delete an agent. The checks mirror the
 *  server's; what the server says to the rest (a duplicate, a person already in the workspace) is shown under the form. */
export function RequestForm({ workspaces, onSubmitted }: Props) {
  const id = useId();
  const [draft, setDraft] = useState<RequestDraft>(() => emptyDraft("add_member", workspaces.length === 1 ? workspaces[0].id : ""));
  const [shown, setShown] = useState(false);
  const [sent, setSent] = useState<string | null>(null);
  const { submit, submitting, failure, clear } = useSubmitRequest();
  const people = useWorkspaceMembers(draft.kind === "remove_member" && draft.projectId ? draft.projectId : null);
  const removable = removablePeople(people.members);
  const workspaceAgents = useWorkspaceAgents(draft.kind === "delete_agent" && draft.projectId ? draft.projectId : null);
  const problems = shown ? draftProblems(draft) : {};

  const set = <K extends keyof RequestDraft>(key: K, value: RequestDraft[K]) => {
    setDraft((current) => ({ ...current, [key]: value }));
    setSent(null);
    clear();
  };
  const field = (name: DraftField) => ({ id: `${id}-${name}`, "aria-invalid": problems[name] ? (true as const) : undefined, "aria-describedby": problems[name] ? `${id}-${name}-error` : undefined });
  const error = (name: DraftField) => problems[name] && <small id={`${id}-${name}-error`} className="field-error" role="alert">{problems[name]}</small>;

  function changeKind(kind: RequestKind) {
    setDraft((current) => ({ ...current, kind, agentName: kind === "delete_agent" ? "" : current.agentName }));
    setShown(false);
    setSent(null);
    clear();
  }

  async function send(event: React.FormEvent) {
    event.preventDefault();
    if (submitting) return;
    setShown(true);
    if (Object.keys(draftProblems(draft)).length) return;
    const request = await submit(draft);
    if (request) {
      setDraft(emptyDraft(draft.kind, draft.projectId));
      setShown(false);
      setSent("Request sent. An administrator will review it; you can follow it in the list below.");
      onSubmitted(request);
    }
  }

  const reasonLength = draft.reason.trim().length;
  return (
    <form className="request-form" onSubmit={(event) => void send(event)} noValidate aria-labelledby={`${id}-title`}>
      <h2 id={`${id}-title`}>New request</h2>
      <p className="muted">Ask an administrator to change who is in a workspace you own, or to build or delete one of its agents.</p>

      <div className="request-form__row">
        <label className="field" htmlFor={`${id}-kind`}>
          <span>What do you need?</span>
          <select id={`${id}-kind`} value={draft.kind} onChange={(event) => changeKind(event.target.value as RequestKind)}>
            {KINDS.map((kind) => <option key={kind} value={kind}>{KIND_LABELS[kind]}</option>)}
          </select>
        </label>
        <div className="request-form__cell">
          <label className="field" htmlFor={`${id}-projectId`}>
            <span>Workspace</span>
            <select {...field("projectId")} value={draft.projectId} onChange={(event) => setDraft((current) => ({ ...current, projectId: event.target.value, subjectUserId: "", agentName: current.kind === "delete_agent" ? "" : current.agentName }))}>
              {workspaces.length !== 1 && <option value="">Choose a workspace</option>}
              {workspaces.map((workspace) => <option key={workspace.id} value={workspace.id}>{workspace.name}</option>)}
            </select>
          </label>
          {error("projectId")}
        </div>
      </div>

      {draft.kind === "add_member" && (
        <div className="request-form__row">
          <div className="request-form__cell">
            <label className="field" htmlFor={`${id}-subjectEmail`}>
              <span>Email address of the person</span>
              <input {...field("subjectEmail")} type="email" value={draft.subjectEmail} placeholder="name@company.com" autoComplete="off" onChange={(event) => set("subjectEmail", event.target.value)} />
            </label>
            {error("subjectEmail")}
            <small className="muted">If they are not in the organization yet, they are invited.</small>
          </div>
          <label className="field" htmlFor={`${id}-subjectName`}>
            <span>Name of the person (optional)</span>
            <input id={`${id}-subjectName`} value={draft.subjectName} maxLength={120} onChange={(event) => set("subjectName", event.target.value)} />
          </label>
        </div>
      )}

      {draft.kind === "remove_member" && (
        <div className="request-form__cell">
          <label className="field" htmlFor={`${id}-subjectUserId`}>
            <span>Person to remove</span>
            <select {...field("subjectUserId")} value={draft.subjectUserId} disabled={!draft.projectId || people.loading || removable.length === 0} onChange={(event) => set("subjectUserId", event.target.value)}>
              <option value="">{!draft.projectId ? "Choose a workspace first" : people.loading ? "Loading people…" : removable.length ? "Choose a person" : "Nobody to remove"}</option>
              {removable.map((person) => <option key={person.user_id} value={person.user_id}>{memberLabel(person)}</option>)}
            </select>
          </label>
          {error("subjectUserId")}
          {people.failure && <small className="field-error" role="alert">{people.failure.message}</small>}
          {draft.projectId && !people.loading && !people.failure && removable.length === 0 && <small className="muted">Nobody in this workspace holds a role of their own that can be removed. Owners cannot be removed with a request.</small>}
        </div>
      )}

      {draft.kind === "create_agent" && (
        <div className="request-form__cell">
          <label className="field" htmlFor={`${id}-agentName`}>
            <span>Name for the agent</span>
            <input {...field("agentName")} value={draft.agentName} maxLength={AGENT_NAME_MAX} autoComplete="off" onChange={(event) => set("agentName", event.target.value)} />
          </label>
          {error("agentName")}
          <small className="muted">{AGENT_NAME_MIN} to {AGENT_NAME_MAX} characters.</small>
        </div>
      )}

      {draft.kind === "delete_agent" && (
        <div className="request-form__cell">
          <label className="field" htmlFor={`${id}-agentName`}>
            <span>Agent to delete</span>
            <select {...field("agentName")} value={draft.agentName} disabled={!draft.projectId || workspaceAgents.loading || workspaceAgents.agents.length === 0} onChange={(event) => set("agentName", event.target.value)}>
              <option value="">{!draft.projectId ? "Choose a workspace first" : workspaceAgents.loading ? "Loading agents…" : workspaceAgents.agents.length ? "Choose an agent" : "No agents"}</option>
              {workspaceAgents.agents.map((name) => <option key={name} value={name}>{name}</option>)}
            </select>
          </label>
          {error("agentName")}
          {workspaceAgents.failure && <small className="field-error" role="alert">{workspaceAgents.failure.message}</small>}
          {draft.projectId && !workspaceAgents.loading && !workspaceAgents.failure && workspaceAgents.agents.length === 0 && <small className="muted">This workspace has no agents.</small>}
        </div>
      )}

      {draft.kind === "create_agent" && (
        <div className="request-form__cell">
          <label className="field" htmlFor={`${id}-agentPurpose`}>
            <span>What the agent is for</span>
            <textarea {...field("agentPurpose")} rows={3} value={draft.agentPurpose} maxLength={PURPOSE_MAX} onChange={(event) => set("agentPurpose", event.target.value)} />
          </label>
          {error("agentPurpose")}
          <small className="muted">At least {PURPOSE_MIN} characters, at most {PURPOSE_MAX}.</small>
        </div>
      )}

      <div className="request-form__cell">
        <label className="field" htmlFor={`${id}-reason`}>
          <span>Reason</span>
          <textarea {...field("reason")} rows={3} value={draft.reason} maxLength={REASON_MAX} onChange={(event) => set("reason", event.target.value)} />
        </label>
        {error("reason")}
        <small className="muted">At least {REASON_MIN} characters, at most {REASON_MAX}. {reasonLength} used.</small>
      </div>

      {failure && <Notice tone="error">{failure.message}</Notice>}
      {sent && <Notice tone="success">{sent}</Notice>}
      <div className="request-form__actions">
        <Button type="submit" disabled={submitting} icon={submitting ? <LoaderCircle className="spin" size={16} /> : <Send size={16} />}>{submitting ? "Sending…" : "Send request"}</Button>
      </div>
    </form>
  );
}
