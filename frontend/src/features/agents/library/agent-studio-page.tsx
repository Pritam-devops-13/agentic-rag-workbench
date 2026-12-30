"use client";

import { Clock, FileText, LayoutGrid, LoaderCircle, Rocket, Save, ShieldCheck, SlidersHorizontal, Sparkles, Trash2, Wrench } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { useWorkspaces } from "@/hooks/use-channels";
import { useModelLabels } from "@/hooks/use-model-labels";
import { useAgentEvaluation } from "@/hooks/use-agent-evaluation";
import { useAgentLibrary } from "@/hooks/use-agent-library";
import { useWorkspaceUser } from "@/hooks/use-workspace-user";
import { draftForRequest, draftFrom, draftsEqual, emptyDraft, normalizeDraft, parseAgentRequest, suggestAgentName, validateDraft, type AgentRequestContext } from "@/lib/agent-draft";
import { isActive, jobVersion } from "@/lib/agent-evaluation";
import type { AgentDraft, RegistryAgentDetail } from "@/lib/types";

import { AdvancedSection, FIELD_TAB, configLine, IdentitySection, InstructionsSection, ToolsSection, type StudioField, type StudioTab, type WorkspaceChoice } from "./agent-studio-sections";
import { EvaluatePanel } from "./evaluate-panel";
import { PromoteConfirm } from "./promote-confirm";
import { GuardrailsSection } from "./studio-guardrails";
import { StudioPlayground } from "./studio-playground";
import { StudioPreview } from "./studio-preview";
import { VersionsPanel } from "./versions-panel";

const LIBRARY = "/app/agents/library";
const TABS: Array<{ key: StudioTab; label: string; icon: ReactNode }> = [
  { key: "overview", label: "Overview", icon: <LayoutGrid size={15} aria-hidden="true" /> },
  { key: "instructions", label: "Instructions", icon: <FileText size={15} aria-hidden="true" /> },
  { key: "tools", label: "Tools", icon: <Wrench size={16} aria-hidden="true" /> },
  { key: "advanced", label: "Advanced", icon: <SlidersHorizontal size={15} aria-hidden="true" /> },
  { key: "guardrails", label: "Guardrails", icon: <ShieldCheck size={15} aria-hidden="true" /> }
];
const FIELD_LABEL: Record<StudioField, string> = { name: "Name", workspace: "Workspace", description: "Description", instructions: "Instructions", handoffs: "Hand-offs", max_steps: "Max steps", max_tokens: "Max tokens", top_p: "Top P", temperature: "Temperature" };
const FIELD_ORDER: StudioField[] = ["name", "workspace", "description", "instructions", "handoffs", "max_steps", "max_tokens", "top_p", "temperature"];

/** The field a change to a draft key reaches (the ones with a rule to break). */
const TOUCHES: Partial<Record<keyof AgentDraft, StudioField>> = { description: "description", instructions: "instructions", handoff_mode: "handoffs", handoffs: "handoffs", max_steps: "max_steps", max_tokens: "max_tokens", top_p: "top_p", temperature: "temperature" };

type Mode = "create" | "override" | "version" | "view";

type Props = {
  /** The agent to open. Absent on the new-agent page. */
  name?: string;
  /** A platform agent to make the organization's own copy of (the new-agent page only). */
  from?: string;
};

/** One agent on its own page: its settings in groups, its versions, and a place to try it. Who may change what is the API's
 *  decision; the page follows it (features.agent_admin, and the agent's `editable`). */
export default function AgentStudioPage({ name, from }: Props) {
  const user = useWorkspaceUser();
  const canManage = user.features?.agent_admin === true;
  const library = useAgentLibrary();
  const target = name ?? from ?? null;
  const openAgent = library.open;
  // An approved request the page was opened for (from Approvals), read from the address once the page is on screen.
  const [request, setRequest] = useState<AgentRequestContext | null | undefined>(undefined);

  useEffect(() => {
    if (target) void openAgent(target);
  }, [target, openAgent]);
  useEffect(() => {
    queueMicrotask(() => setRequest(canManage ? parseAgentRequest(window.location.search) : null));
  }, [canManage]);

  const detail = library.detail && library.detail.name === target ? library.detail : null;
  const creating = name === undefined;

  if (creating && !canManage) {
    return <div className="studio"><p className="workflow-panel" role="alert">Only administrators can create agents. Owners can ask for one under My requests.</p><Link href={LIBRARY}>Back to the agent library</Link></div>;
  }
  if (target && library.detailError && !detail) {
    return (
      <div className="studio">
        <div className="workflow-panel"><Notice tone="error">{library.detailError}</Notice><Button variant="secondary" onClick={() => void openAgent(target)}>Try again</Button> <Link href={LIBRARY}>Back to the agent library</Link></div>
      </div>
    );
  }
  if ((target && !detail) || request === undefined) {
    return <div className="studio"><p role="status">{target ? "Opening agent…" : "Opening…"}</p></div>;
  }

  const mode: Mode = creating ? (from ? "override" : "create") : canManage && detail?.editable ? "version" : "view";
  const shell = (workspaces: WorkspaceChoice["options"], workspacesLoading: boolean) => (
    <StudioShell key={`${mode}:${target ?? "new"}`} mode={mode} detail={detail} library={library} request={request ?? null} canManage={canManage} workspaces={workspaces} workspacesLoading={workspacesLoading} />
  );
  return mode === "create" || mode === "override" ? <WithWorkspaces render={shell} /> : shell([], false);
}

/** The workspaces a new agent can be placed in; read only when the page is for a new agent. */
function WithWorkspaces({ render }: { render: (workspaces: Array<{ id: string; name: string }>, loading: boolean) => ReactNode }) {
  const { workspaces, loading } = useWorkspaces();
  return <>{render(workspaces.map(({ id, name }) => ({ id, name })), loading)}</>;
}

type ShellProps = {
  mode: Mode;
  detail: RegistryAgentDetail | null;
  library: ReturnType<typeof useAgentLibrary>;
  request: AgentRequestContext | null;
  canManage: boolean;
  workspaces: Array<{ id: string; name: string }>;
  workspacesLoading: boolean;
};

function StudioShell({ mode, detail, library, request, canManage, workspaces, workspacesLoading }: ShellProps) {
  const labelOf = useModelLabels();
  const router = useRouter();
  const id = useId();
  const creating = mode === "create" || mode === "override";
  const readOnly = mode === "view";
  const buildingFor = mode === "create" && request && !request.deleteAgent ? request : null;
  const initial = useMemo<AgentDraft>(() => (detail ? draftFrom(detail) : buildingFor ? draftForRequest(buildingFor) : emptyDraft()), [detail, buildingFor]);
  const [baseline, setBaseline] = useState<AgentDraft>(initial);
  const [draft, setDraft] = useState<AgentDraft>(initial);
  const initialName = mode === "override" && detail ? detail.name : buildingFor ? suggestAgentName(buildingFor.name) : "";
  const [name, setName] = useState(initialName);
  const [projectId, setProjectId] = useState("");
  const [touched, setTouched] = useState<StudioField[]>([]);
  const [tab, setTab] = useState<StudioTab>("overview");
  const [tryChoice, setTryChoice] = useState("live");
  const [history, setHistory] = useState(false);
  const [evaluateOf, setEvaluateOf] = useState<number | null>(null);
  const [confirmingPromote, setConfirmingPromote] = useState(false);
  const [confirmingDelete, setConfirmingDelete] = useState(request?.deleteAgent === detail?.name && detail !== null);
  const [typed, setTyped] = useState("");
  const refs = useRef<Partial<Record<StudioField, HTMLElement | null>>>({});
  const pendingFocus = useRef<StudioField | null>(null);

  const self = detail && !creating ? detail.name : mode === "override" && detail ? detail.name : name;
  const limits = library.options?.limits;
  const lockedProject = buildingFor?.projectId ? { id: buildingFor.projectId, name: workspaces.find((item) => item.id === buildingFor.projectId)?.name ?? buildingFor.projectId } : null;
  const chosenProject = lockedProject?.id ?? projectId;
  const found = useMemo(() => validateDraft(self, draft, limits), [self, draft, limits]);
  const workspaceMissing = creating && !chosenProject;
  const problems = FIELD_ORDER.filter((field) => (field === "workspace" ? workspaceMissing : Boolean(found[field])));
  const valid = problems.length === 0;
  const dirty = (creating && (name !== initialName || projectId !== "")) || !draftsEqual(draft, baseline);
  const busy = library.busy !== null;
  const manageable = canManage && mode === "version";
  const staging = detail?.versions.find((item) => item.staging) ?? null;
  const live = detail?.versions.find((item) => item.production)?.version ?? null;

  const evaluatable = manageable && detail ? detail.name : null;
  const evaluation = useAgentEvaluation(evaluatable, () => { if (evaluatable) void library.reload(evaluatable); });
  const evaluating = evaluation.job && isActive(evaluation.job) && detail ? jobVersion(evaluation.job, detail.name) : null;
  const evaluated = evaluateOf === null || !detail ? null : detail.versions.find((item) => item.version === evaluateOf);

  const touch = useCallback((field: StudioField) => setTouched((current) => (current.includes(field) ? current : [...current, field])), []);
  const set = useCallback(<K extends keyof AgentDraft>(key: K, value: AgentDraft[K]) => {
    setDraft((current) => ({ ...current, [key]: value }));
    const field = TOUCHES[key];
    if (field) touch(field);
  }, [touch]);
  const shown = useMemo(() => Object.fromEntries(Object.entries(found).filter(([field]) => touched.includes(field as StudioField))), [found, touched]);

  // Leaving with unsaved changes is asked about, in the browser and on the way back to the library.
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);
  useEffect(() => {
    const field = pendingFocus.current;
    if (field) { pendingFocus.current = null; refs.current[field]?.focus(); }
  }, [tab]);
  const guardLeave = (event: React.MouseEvent) => {
    if (dirty && !window.confirm("Discard your unsaved changes?")) event.preventDefault();
  };

  function jumpTo(field: StudioField) {
    pendingFocus.current = field;
    if (FIELD_TAB[field] === tab) { pendingFocus.current = null; refs.current[field]?.focus(); } else setTab(FIELD_TAB[field]);
  }

  function finishRequest() {
    try { window.history.replaceState(null, "", window.location.pathname); } catch { /* the address stays as it is */ }
  }

  async function save() {
    if (!valid || busy || readOnly) return;
    const clean = normalizeDraft(draft);
    if (mode === "version" && detail) {
      if (await library.addVersion(detail.name, clean)) {
        setBaseline(clean);
        setDraft(clean);
        setTouched([]);
        setTryChoice("staging");
      }
      return;
    }
    if (await library.create(self, clean, { project_id: chosenProject, request_id: buildingFor?.requestId ?? null })) {
      if (buildingFor) finishRequest();
      router.replace(`${LIBRARY}/${encodeURIComponent(self)}`);
    }
  }

  async function remove() {
    if (!detail) return;
    const forRequest = request?.deleteAgent === detail.name ? request.requestId : null;
    if (await library.remove(detail.name, forRequest)) {
      if (forRequest) finishRequest();
      router.push(LIBRARY);
    }
  }

  const workspace: WorkspaceChoice = {
    choosable: creating,
    options: workspaces,
    loading: workspacesLoading,
    value: projectId,
    onChange: (next) => { setProjectId(next); touch("workspace"); },
    locked: lockedProject,
    label: detail?.project_name?.trim() || (detail?.project_id ? "A workspace" : "Built-in"),
    error: workspaceMissing && touched.includes("workspace")
  };
  const sectionProps = { id, draft, set, errors: shown, refs, readOnly };
  const title = mode === "create" ? "New agent" : detail?.name ?? "Agent";
  const submitLabel = mode === "create" ? "Create agent" : mode === "override" ? "Save" : "Save as new version";
  const notes: Record<Mode, string> = {
    create: "Goes live as version 1 in the workspace you choose.",
    override: "Goes live as version 1 in the workspace you choose.",
    version: "Saved to staging; promote it to go live.",
    view: ""
  };
  const reason = !dirty || busy ? undefined : workspaceMissing && problems.length === 1 ? "Choose a workspace" : !valid ? "Fix the errors above" : undefined;
  const hasPlayground = !creating && detail !== null;

  return (
    <div className="studio">
      <nav className="studio-crumbs" aria-label="Breadcrumb">
        <Link href="/app/agents" onClick={guardLeave}>Agents</Link><span aria-hidden="true">/</span>
        <Link href={LIBRARY} onClick={guardLeave}>Agent library</Link><span aria-hidden="true">/</span>
        <span aria-current="page">{mode === "create" ? "New agent" : detail?.name}</span>
      </nav>

      {library.notice && <Notice tone={library.notice.tone} onDismiss={library.dismissNotice}>{library.notice.text}</Notice>}
      {library.error && <Notice tone="error">{library.error}</Notice>}
      {request && (request.deleteAgent === detail?.name || buildingFor) && (
        <div className="agent-request-banner" role="status">
          {request.deleteAgent ? `Deleting this agent for request ${request.requestId}. Type its name to confirm.` : `Building this agent for request ${request.requestId}`}
        </div>
      )}

      <header className="studio-head">
        <div className="studio-head__main">
          <div className="studio-head__title">
            <h1>{title}</h1>
            <span className="agent-detail__chips">
              {detail && <span className="document-state">Live v{detail.version}</span>}
              {staging && <span className="document-state document-state--draft">Staging v{staging.version}</span>}
              {detail?.source === "platform" && <span className="document-state document-state--draft">Platform agent</span>}
            </span>
          </div>
          {detail && <p className="studio-head__description muted">{detail.description}</p>}
        </div>
        <div className="studio-head__actions">
          {manageable && <Button variant="secondary" onClick={() => setHistory((open) => !open)} aria-expanded={history} icon={<Clock size={15} />}>Version history</Button>}
          {manageable && staging && !confirmingPromote && <Button onClick={() => setConfirmingPromote(true)} disabled={busy} icon={<Rocket size={15} />}>Promote to live</Button>}
        </div>
      </header>

      {mode === "override" && <div className="studio-info" role="status">Customizing a platform agent. Saving creates your organization&apos;s own copy in the workspace you choose.</div>}

      {manageable && staging && confirmingPromote && (
        <div className="studio-confirm" role="group" aria-label={`Confirm making version ${staging.version} live`}>
          <PromoteConfirm
            version={staging.version}
            evaluation={staging.evaluation}
            gate={staging.gate}
            busy={busy}
            onConfirm={(reason) => { setConfirmingPromote(false); if (detail) void library.promote(detail.name, staging.version, reason); }}
            onCancel={() => setConfirmingPromote(false)}
          />
        </div>
      )}

      {mode === "view" && detail && canManage && (
        <div className="agent-detail__actions">
          <Link className="button button--secondary" href={`/app/agents/new?from=${encodeURIComponent(detail.name)}`}><span>Customize</span></Link>
          <span className="muted">This is a platform agent, shared by every organization. Customizing creates your organization&apos;s own copy, placed in a workspace you choose.</span>
        </div>
      )}
      {mode === "view" && !canManage && <p className="muted">Administrators can create and change agents.</p>}

      {manageable && history && detail && (
        <section className="studio-history" aria-label="Version history">
          <VersionsPanel name={detail.name} versions={detail.versions} busy={busy} onPromote={(version, reason) => void library.promote(detail.name, version, reason)} onTry={(version) => setTryChoice(String(version))} onEvaluate={setEvaluateOf} evaluating={evaluating} />
          {evaluated && (
            <EvaluatePanel
              key={`${detail.name}:${evaluated.version}`}
              name={detail.name}
              version={evaluated.version}
              comparedWith={live !== null && live !== evaluated.version ? live : null}
              evaluation={evaluated.evaluation}
              job={evaluation.job && jobVersion(evaluation.job, detail.name) === evaluated.version ? evaluation.job : null}
              starting={evaluation.starting}
              error={evaluation.error}
              gated={detail.promotion_gate === "require_eval"}
              onStart={(questions) => void evaluation.start(evaluated.version, questions)}
              onLoadRecent={evaluation.recentQuestions}
              onClose={() => setEvaluateOf(null)}
            />
          )}
        </section>
      )}

      <div className="studio-layout">
        <form className="studio-main agent-form" noValidate aria-label={mode === "version" ? `New version of ${detail?.name}` : title} onSubmit={(event) => { event.preventDefault(); void save(); }}>
          <div className="studio-tabs" role="tablist" aria-label="Agent settings">
            {TABS.map((item) => (
              <button type="button" key={item.key} role="tab" id={`${id}-tab-${item.key}`} aria-selected={tab === item.key} aria-controls={`${id}-panel`} onClick={() => setTab(item.key)}>
                {item.icon}<span>{item.label}</span>{item.key === "tools" && <span className="studio-tabs__count">{draft.tools.length}</span>}
              </button>
            ))}
          </div>

          {!readOnly && touched.length > 0 && problems.length > 0 && (
            <div className="studio-summary" role="group" aria-label="Problems to fix">
              <strong>{problems.length === 1 ? "One thing needs attention" : `${problems.length} things need attention`} before this can be saved:</strong>
              <ul>{problems.map((field) => <li key={field}><button type="button" className="link-button" onClick={() => jumpTo(field)}>{FIELD_LABEL[field]}</button></li>)}</ul>
            </div>
          )}

          <div id={`${id}-panel`} role="tabpanel" aria-label={`${TABS.find((item) => item.key === tab)?.label} settings`} className="studio-panel">
            {tab === "overview" && (
              <>
                {detail && detail.warnings.length > 0 && <ul className="agent-warnings" aria-label="Warnings">{detail.warnings.map((warning) => <li key={warning}>{warning}</li>)}</ul>}
                <section aria-label="Identity"><h2 className="studio-section">Identity</h2><p className="studio-section__hint">Its name, the workspace it belongs to, and what it is for.</p>
                  <IdentitySection
                    {...sectionProps}
                    nameEditable={mode === "create"}
                    name={self}
                    onName={(next) => { setName(next); touch("name"); }}
                    nameError={touched.includes("name") ? found.name : undefined}
                    nameHelp={mode === "create" ? "Lowercase letters, digits and hyphens. It cannot be changed later." : mode === "override" ? "The name stays the same, so the organization's copy replaces the platform's." : "The name cannot be changed."}
                    workspace={workspace}
                  />
                </section>
                {detail && <p className="studio-config-line muted">{configLine(detail, labelOf)}</p>}
                {manageable && detail && (
                  <section aria-label="Danger zone" className="studio-danger">
                    <h2 className="studio-section">Delete</h2><p className="studio-section__hint">Removes the agent and every version for good.</p>
                    {confirmingDelete ? (
                      <div className="agent-detail__confirm" role="group" aria-label="Confirm deleting">
                        <label className="field" htmlFor={`${id}-confirm`}>
                          <span>Type <strong>{detail.name}</strong> to delete it for good. Every version is erased and this cannot be undone.</span>
                          <input id={`${id}-confirm`} value={typed} autoComplete="off" onChange={(event) => setTyped(event.target.value)} />
                        </label>
                        <Button type="button" variant="danger" disabled={busy || typed !== detail.name} onClick={() => { setConfirmingDelete(false); setTyped(""); void remove(); }}>Delete agent</Button>
                        <Button type="button" variant="ghost" onClick={() => { setConfirmingDelete(false); setTyped(""); }}>Cancel</Button>
                      </div>
                    ) : <Button type="button" variant="ghost" onClick={() => setConfirmingDelete(true)} disabled={busy} icon={<Trash2 size={15} />}>Delete</Button>}
                  </section>
                )}
              </>
            )}
            {tab === "instructions" && <InstructionsSection {...sectionProps} limits={limits} />}
            {tab === "tools" && <ToolsSection {...sectionProps} options={library.options} agentNames={library.agents.map((agent) => agent.name)} self={self} />}
            {tab === "guardrails" && <GuardrailsSection />}
            {tab === "advanced" && (
              <AdvancedSection
                {...sectionProps}
                options={library.options}
                onResetGeneration={() => { setDraft((current) => ({ ...current, max_tokens: null, top_p: null, temperature: null })); touch("max_tokens"); }}
              />
            )}
          </div>

          {!readOnly && notes[mode] && <p className="studio-note muted">{notes[mode]}</p>}
          {!readOnly && (
            <div className="studio-bar">
              <span className={dirty ? "studio-bar__status studio-bar__status--dirty" : "studio-bar__status"} role="status"><i className="studio-bar__dot" aria-hidden="true" />{dirty ? "Unsaved changes" : "No changes"}</span>
              <span className="agent-form__actions">
                <Button type="button" variant="ghost" onClick={() => { setDraft(baseline); setName(initialName); setProjectId(""); setTouched([]); }} disabled={!dirty || busy}>Discard</Button>
                <Button type="submit" className="btn-studio-primary" disabled={!dirty || !valid || busy} title={reason ?? (dirty ? undefined : "Nothing to save yet")} aria-describedby={reason ? `${id}-save-reason` : undefined} icon={busy ? <LoaderCircle className="spin" size={18} /> : creating ? <Sparkles size={18} /> : <Save size={18} />}>{submitLabel}</Button>
                {reason && <span id={`${id}-save-reason`} className="sr-only">{reason}</span>}
              </span>
            </div>
          )}
        </form>

        {hasPlayground && detail ? (
          <StudioPlayground detail={detail} canTryVersions={manageable} tryChoice={tryChoice} onTryChoice={setTryChoice} editing={!readOnly} />
        ) : (
          <StudioPreview customizing={mode === "override"} nameRequired={mode === "create"} name={self} draft={draft} errors={found} workspaceId={chosenProject} workspaceName={lockedProject?.name ?? workspaces.find((item) => item.id === chosenProject)?.name ?? null} />
        )}
      </div>
    </div>
  );
}
