"use client";

import { ArrowLeft, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useId, useMemo, useState } from "react";

import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { PageHeading } from "@/components/ui/page-heading";
import { apiRequest, ApiError } from "@/lib/api";
import type {
  CiGateListResponse,
  CiGateRun,
  DriftRunList,
  DriftRunReport,
  DriftRunSummary,
  OrgEvalKind,
  OrgEvalRunList,
  OrgEvalRunSummary,
  PlatformDriftOrgSummary,
  PlatformDriftOverview
} from "@/lib/types";

import { DriftTrendChart } from "./drift-trend-chart";

type TopTab = "organizations" | "ci-gate";
type EvalTab = "drift" | OrgEvalKind;

const CI_PRIMARY_METRICS: Record<string, string> = {
  scorers: "factuality/mean",
  guardrails: "injection_recall",
  retrieval: "mrr",
  faithfulness: "grounded_mean_score",
  tool_correctness: "mean_correctness_score"
};

const EVAL_TABS: Array<{ key: EvalTab; label: string }> = [
  { key: "drift", label: "Prompt drift gate" },
  { key: "agents", label: "Agent eval gate" },
  { key: "judge", label: "Judge" },
  { key: "scorers", label: "Scorers" },
  { key: "retrieval", label: "Retrieval" }
];

function messageOf(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error) return error.message;
  return "Request failed.";
}

function formatScore(value: number | null | undefined): string {
  return value === null || value === undefined ? "—" : value.toFixed(2);
}

function formatDelta(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return `${value > 0 ? "+" : ""}${value.toFixed(2)}`;
}

function formatTime(value: string | null): string {
  if (!value) return "—";
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleString();
}

function outcomeClass(outcome: string | null): string {
  if (outcome === "pass" || outcome === "baseline") return "document-state";
  return "document-state document-state--draft";
}

function versionPair(run: { prompt_version: number | null; baseline_version: number | null }): string {
  if (run.prompt_version !== null && run.baseline_version !== null && run.prompt_version !== run.baseline_version) {
    return `v${run.baseline_version} → v${run.prompt_version}`;
  }
  return run.prompt_version !== null ? `v${run.prompt_version}` : "—";
}

function evalToTrendRun(run: OrgEvalRunSummary): DriftRunSummary {
  return {
    run_id: run.run_id,
    run_name: run.run_name,
    status: run.status,
    start_time: run.start_time,
    end_time: run.end_time,
    mode: run.kind,
    outcome: run.incomplete ? "inconclusive" : run.status === "FINISHED" ? "pass" : run.status,
    prompt_name: run.subject ?? run.primary_metric_name ?? run.kind,
    prompt_version: run.version,
    baseline_version: run.baseline_version,
    model: null,
    baseline_model: null,
    judge_model: null,
    dataset_name: null,
    dataset_id: null,
    dataset_digest: null,
    git_sha: null,
    drift_series: null,
    mean_score: run.primary_metric_value,
    pass_rate: run.metrics.pass_rate ?? run.metrics["candidate.pass_rate"] ?? null,
    mean_delta: run.delta,
    pass_rate_delta: null,
    cases: null,
    paired_cases: null,
    added_cases: null,
    removed_cases: null,
    current_tokens: null,
    baseline_tokens: null
  };
}

export default function PlatformDriftPage() {
  const [topTab, setTopTab] = useState<TopTab>("organizations");
  const [overview, setOverview] = useState<PlatformDriftOverview | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // CI quality gate tab state
  const [ciGate, setCiGate] = useState<CiGateListResponse | null>(null);
  const [ciLoading, setCiLoading] = useState(false);
  const [ciError, setCiError] = useState<string | null>(null);
  const [ciBranchFilter, setCiBranchFilter] = useState("");
  const [ciStatusFilter, setCiStatusFilter] = useState("");
  const [ciTrendSuite, setCiTrendSuite] = useState("retrieval");

  const [selectedOrg, setSelectedOrg] = useState<PlatformDriftOrgSummary | null>(null);
  const [tab, setTab] = useState<EvalTab>("drift");

  // Prompt drift tab state
  const [runList, setRunList] = useState<DriftRunList | null>(null);
  const [runsLoading, setRunsLoading] = useState(false);
  const [runsError, setRunsError] = useState<string | null>(null);
  const [promptFilter, setPromptFilter] = useState("");
  const [modeFilter, setModeFilter] = useState("");
  const [outcomeFilter, setOutcomeFilter] = useState("");
  const [datasetFilter, setDatasetFilter] = useState("");
  const [report, setReport] = useState<DriftRunReport | null>(null);
  const [reportLoading, setReportLoading] = useState(false);
  const [reportError, setReportError] = useState<string | null>(null);
  const [activeRunId, setActiveRunId] = useState<string | null>(null);

  // Other per-org eval experiment tabs (agents / judge / scorers / retrieval)
  const [evalList, setEvalList] = useState<OrgEvalRunList | null>(null);
  const [evalLoading, setEvalLoading] = useState(false);
  const [evalError, setEvalError] = useState<string | null>(null);
  const [subjectFilter, setSubjectFilter] = useState("");

  const promptId = useId();
  const modeId = useId();
  const outcomeId = useId();
  const datasetId = useId();
  const subjectId = useId();
  const ciBranchId = useId();
  const ciStatusId = useId();
  const ciSuiteId = useId();

  const refreshOverview = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await apiRequest<PlatformDriftOverview>("/platform/drift/overview");
      setOverview(data);
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let active = true;
    void apiRequest<PlatformDriftOverview>("/platform/drift/overview")
      .then((data) => {
        if (active) setOverview(data);
      })
      .catch((err: unknown) => {
        if (active) setError(messageOf(err));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  const loadRuns = useCallback(
    async (
      orgId: string,
      filters: { prompt: string; mode: string; outcome: string; dataset: string }
    ) => {
      setRunsLoading(true);
      setRunsError(null);
      setReport(null);
      setReportError(null);
      setActiveRunId(null);
      const query = new URLSearchParams({ limit: "50" });
      if (filters.prompt) query.set("prompt", filters.prompt);
      if (filters.mode) query.set("mode", filters.mode);
      if (filters.outcome) query.set("outcome", filters.outcome);
      if (filters.dataset) query.set("dataset", filters.dataset);
      try {
        const result = await apiRequest<DriftRunList>(
          `/platform/drift/organizations/${encodeURIComponent(orgId)}/runs?${query.toString()}`
        );
        setRunList(result);
      } catch (err) {
        setRunList(null);
        setRunsError(messageOf(err));
      } finally {
        setRunsLoading(false);
      }
    },
    []
  );

  const loadEvals = useCallback(async (orgId: string, kind: OrgEvalKind, subject: string) => {
    setEvalLoading(true);
    setEvalError(null);
    const query = new URLSearchParams({ kind, limit: "50" });
    if (subject) query.set("subject", subject);
    try {
      const result = await apiRequest<OrgEvalRunList>(
        `/platform/drift/organizations/${encodeURIComponent(orgId)}/evals?${query.toString()}`
      );
      setEvalList(result);
    } catch (err) {
      setEvalList(null);
      setEvalError(messageOf(err));
    } finally {
      setEvalLoading(false);
    }
  }, []);

  const loadCiGate = useCallback(async (branch: string, status: string) => {
    setCiLoading(true);
    setCiError(null);
    const query = new URLSearchParams({ limit: "50" });
    if (branch) query.set("branch", branch);
    if (status) query.set("status", status);
    try {
      const result = await apiRequest<CiGateListResponse>(`/platform/drift/ci-gate?${query.toString()}`);
      setCiGate(result);
      if (result.suite_names.length) {
        setCiTrendSuite((current) =>
          result.suite_names.includes(current)
            ? current
            : result.suite_names.includes("retrieval")
              ? "retrieval"
              : result.suite_names[0]
        );
      }
    } catch (err) {
      setCiGate(null);
      setCiError(messageOf(err));
    } finally {
      setCiLoading(false);
    }
  }, []);

  function openOrg(org: PlatformDriftOrgSummary) {
    setSelectedOrg(org);
    setTab("drift");
    setPromptFilter("");
    setModeFilter("");
    setOutcomeFilter("");
    setDatasetFilter("");
    setSubjectFilter("");
    setEvalList(null);
    setEvalError(null);
    void loadRuns(org.org_id, { prompt: "", mode: "", outcome: "", dataset: "" });
  }

  function switchTab(next: EvalTab) {
    setTab(next);
    if (!selectedOrg) return;
    if (next === "drift") {
      void loadRuns(selectedOrg.org_id, {
        prompt: promptFilter,
        mode: modeFilter,
        outcome: outcomeFilter,
        dataset: datasetFilter
      });
    } else {
      setSubjectFilter("");
      void loadEvals(selectedOrg.org_id, next, "");
    }
  }

  function applyFilter(next: { prompt: string; mode: string; outcome: string; dataset: string }) {
    setPromptFilter(next.prompt);
    setModeFilter(next.mode);
    setOutcomeFilter(next.outcome);
    setDatasetFilter(next.dataset);
    if (selectedOrg) void loadRuns(selectedOrg.org_id, next);
  }

  async function inspectRun(runId: string) {
    if (!selectedOrg) return;
    setActiveRunId(runId);
    setReportLoading(true);
    setReportError(null);
    setReport(null);
    try {
      const data = await apiRequest<DriftRunReport>(
        `/platform/drift/organizations/${encodeURIComponent(selectedOrg.org_id)}/runs/${encodeURIComponent(runId)}`
      );
      setReport(data);
    } catch (err) {
      setReportError(messageOf(err));
    } finally {
      setReportLoading(false);
    }
  }

  const totals = useMemo(() => {
    const orgs = overview?.organizations ?? [];
    return {
      orgsWithPolicies: orgs.filter((o) => o.policies > 0).length,
      policies: overview?.policies.length ?? 0,
      regressions: orgs.reduce((sum, o) => sum + o.regressions, 0),
      inconclusive: orgs.reduce((sum, o) => sum + o.inconclusive, 0)
    };
  }, [overview]);

  const evalTrendRuns = useMemo(
    () => (evalList?.runs ?? []).map(evalToTrendRun),
    [evalList]
  );

  const primaryChartTitle = useMemo(() => {
    if (tab === "agents") return "Agent candidate mean score trend";
    if (tab === "judge") return "Judge mean score trend";
    if (tab === "retrieval") return "Retrieval MRR trend";
    if (tab === "scorers") return `${evalList?.runs.find((r) => r.primary_metric_name)?.primary_metric_name ?? "Scorer"} trend`;
    return "Mean score trend";
  }, [tab, evalList]);

  const ciTrendRuns = useMemo<DriftRunSummary[]>(() => {
    const runs = ciGate?.runs ?? [];
    return runs.map((run: CiGateRun) => {
      const suite = run.suites.find((s) => s.name === ciTrendSuite);
      const preferred = CI_PRIMARY_METRICS[ciTrendSuite];
      const metricKey = suite
        ? preferred && suite.metrics[preferred] !== undefined
          ? preferred
          : Object.keys(suite.metrics).sort()[0]
        : undefined;
      const value = suite && metricKey ? suite.metrics[metricKey] : null;
      return {
        run_id: String(run.id),
        run_name: `${run.git_sha.slice(0, 8)} (${run.branch})`,
        status: run.status === "pass" ? "FINISHED" : "FAILED",
        start_time: run.created_at,
        end_time: run.created_at,
        mode: "ci-gate",
        outcome: run.status === "pass" ? "pass" : "regression",
        prompt_name: metricKey ? `${ciTrendSuite}:${metricKey}` : ciTrendSuite,
        prompt_version: null,
        baseline_version: null,
        model: null,
        baseline_model: null,
        judge_model: null,
        dataset_name: null,
        dataset_id: null,
        dataset_digest: null,
        git_sha: run.git_sha,
        drift_series: null,
        mean_score: value,
        pass_rate: null,
        mean_delta: null,
        pass_rate_delta: null,
        cases: null,
        paired_cases: null,
        added_cases: null,
        removed_cases: null,
        current_tokens: null,
        baseline_tokens: null
      };
    });
  }, [ciGate, ciTrendSuite]);

  return (
    <div className="page-stack">
      <PageHeading
        title="Drift & evaluations"
        description="Cross-organization prompt and agent evaluation gate scores, judge, scorer, and retrieval metrics. Strictly content-free: no customer prompts, answers, or documents are exposed."
        actions={
          <Button
            variant="secondary"
            disabled={loading || runsLoading || evalLoading}
            icon={<RefreshCw className={loading || runsLoading || evalLoading ? "spin" : ""} size={16} />}
            onClick={() => {
              void refreshOverview();
              if (selectedOrg) {
                if (tab === "drift") {
                  void loadRuns(selectedOrg.org_id, {
                    prompt: promptFilter,
                    mode: modeFilter,
                    outcome: outcomeFilter,
                    dataset: datasetFilter
                  });
                } else {
                  void loadEvals(selectedOrg.org_id, tab, subjectFilter);
                }
              } else if (topTab === "ci-gate") {
                void loadCiGate(ciBranchFilter, ciStatusFilter);
              }
            }}
          >
            Refresh
          </Button>
        }
      />

      {error && <Notice tone="error">{error}</Notice>}
      {overview && !overview.judge_configured && (
        <Notice tone="info">No judge model is configured on this server (PROMPT_DRIFT_JUDGE_MODEL). Historical MLflow runs remain readable.</Notice>
      )}
      {overview && !overview.names_complete && (
        <Notice tone="info">Organization display names could not be loaded from WorkOS; showing organization IDs instead.</Notice>
      )}
      {overview?.truncated && (
        <Notice tone="info">Showing the first 1,000 evaluation policies.</Notice>
      )}

      {selectedOrg ? (
        <div className="page-stack">
          <div>
            <Button
              variant="ghost"
              icon={<ArrowLeft size={16} />}
              onClick={() => {
                setSelectedOrg(null);
                setRunList(null);
                setEvalList(null);
                setReport(null);
                setActiveRunId(null);
                setRunsError(null);
                setEvalError(null);
                setReportError(null);
              }}
            >
              Back to organizations
            </Button>
          </div>

          <section className="workflow-panel" aria-label={`Evaluations for ${selectedOrg.name ?? selectedOrg.org_id}`}>
            <header className="agent-detail__head">
              <div>
                <h2>{selectedOrg.name ?? selectedOrg.org_id}</h2>
                <p className="muted">
                  Workspace: {tab === "drift" ? (runList?.workspace ?? "—") : (evalList?.workspace ?? "—")} · Org ID: {selectedOrg.org_id}
                </p>
              </div>
            </header>

            <div className="agent-chips" role="tablist" aria-label="Evaluation experiment views">
              {EVAL_TABS.map((item) => (
                <button
                  key={item.key}
                  type="button"
                  role="tab"
                  aria-selected={tab === item.key}
                  className="agent-chip"
                  onClick={() => switchTab(item.key)}
                >
                  {item.label}
                </button>
              ))}
            </div>

            {tab === "drift" ? (
              <>
                <div className="agent-filters">
                  <label className="field" htmlFor={promptId}>
                    <span>Prompt</span>
                    <select
                      id={promptId}
                      className="agent-select"
                      value={promptFilter}
                      onChange={(e) => applyFilter({ prompt: e.target.value, mode: modeFilter, outcome: outcomeFilter, dataset: datasetFilter })}
                    >
                      <option value="">All prompts</option>
                      {(runList?.prompts ?? []).map((p) => (
                        <option key={p} value={p}>{p}</option>
                      ))}
                    </select>
                  </label>
                  <label className="field" htmlFor={modeId}>
                    <span>Mode</span>
                    <select
                      id={modeId}
                      className="agent-select"
                      value={modeFilter}
                      onChange={(e) => applyFilter({ prompt: promptFilter, mode: e.target.value, outcome: outcomeFilter, dataset: datasetFilter })}
                    >
                      <option value="">All modes</option>
                      <option value="candidate">candidate</option>
                      <option value="production">production</option>
                    </select>
                  </label>
                  <label className="field" htmlFor={outcomeId}>
                    <span>Outcome</span>
                    <select
                      id={outcomeId}
                      className="agent-select"
                      value={outcomeFilter}
                      onChange={(e) => applyFilter({ prompt: promptFilter, mode: modeFilter, outcome: e.target.value, dataset: datasetFilter })}
                    >
                      <option value="">All outcomes</option>
                      <option value="pass">pass</option>
                      <option value="baseline">baseline</option>
                      <option value="regression">regression</option>
                      <option value="inconclusive">inconclusive</option>
                    </select>
                  </label>
                  <label className="field" htmlFor={datasetId}>
                    <span>Dataset</span>
                    <select
                      id={datasetId}
                      className="agent-select"
                      value={datasetFilter}
                      onChange={(e) => applyFilter({ prompt: promptFilter, mode: modeFilter, outcome: outcomeFilter, dataset: e.target.value })}
                    >
                      <option value="">All datasets</option>
                      {(runList?.datasets ?? []).map((d) => (
                        <option key={d} value={d}>{d}</option>
                      ))}
                    </select>
                  </label>
                </div>

                {runsError && <Notice tone="error">{runsError}</Notice>}
                {runList?.experiment_state === "missing" && (
                  <Notice tone="info">No MLflow prompt-drift experiment exists yet for this workspace.</Notice>
                )}
                {runList?.experiment_state === "deleted" && (
                  <Notice tone="info">The MLflow prompt-drift experiment for this workspace is soft-deleted.</Notice>
                )}
                {runList?.mixed_datasets && (
                  <Notice tone="info">Runs below span multiple datasets or dataset IDs. Filter by dataset before comparing scores.</Notice>
                )}
                {runList?.mixed_models && (
                  <Notice tone="info">Runs below span multiple generation or judge models. Verify model tags before attributing score shifts to prompts.</Notice>
                )}
                {runList?.truncated && (
                  <Notice tone="info">Run history was capped at the most recent runs matching your filters.</Notice>
                )}

                {runsLoading ? (
                  <p role="status">Loading MLflow drift runs…</p>
                ) : runList && runList.runs.length > 0 ? (
                  <>
                    <DriftTrendChart runs={runList.runs} />
                    <table className="people-table">
                      <thead>
                        <tr>
                          <th scope="col">Prompt</th>
                          <th scope="col">Versions</th>
                          <th scope="col">Mode</th>
                          <th scope="col">Model / Dataset</th>
                          <th scope="col">Outcome</th>
                          <th scope="col">Mean</th>
                          <th scope="col">Delta</th>
                          <th scope="col">Cases</th>
                          <th scope="col">Started</th>
                          <th scope="col"><span className="sr-only">Actions</span></th>
                        </tr>
                      </thead>
                      <tbody>
                        {runList.runs.map((run) => (
                          <tr key={run.run_id} aria-current={activeRunId === run.run_id ? "true" : undefined}>
                            <td><strong>{run.prompt_name ?? "—"}</strong></td>
                            <td>{versionPair(run)}</td>
                            <td>{run.mode ?? "—"}</td>
                            <td>
                              <div>{run.model ?? "—"}</div>
                              <small className="muted">{run.dataset_name ?? "—"}</small>
                            </td>
                            <td>
                              <span className={outcomeClass(run.outcome)}>
                                {run.outcome ?? run.status}
                              </span>
                              {run.status !== "FINISHED" && <div className="muted">{run.status}</div>}
                            </td>
                            <td>{formatScore(run.mean_score)}</td>
                            <td>{formatDelta(run.mean_delta)}</td>
                            <td>
                              {run.paired_cases !== null ? `${run.paired_cases} paired` : run.cases ?? "—"}
                              {(run.added_cases || run.removed_cases) ? (
                                <div className="muted">+{run.added_cases ?? 0} / -{run.removed_cases ?? 0}</div>
                              ) : null}
                            </td>
                            <td>{formatTime(run.start_time)}</td>
                            <td className="people-table__actions">
                              <Button variant="secondary" disabled={reportLoading} onClick={() => void inspectRun(run.run_id)}>
                                Inspect scores
                              </Button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </>
                ) : runList && runList.experiment_state === "active" ? (
                  <p className="muted">No drift runs matched the current filters.</p>
                ) : null}
              </>
            ) : (
              <>
                {tab === "agents" && (evalList?.subjects.length ?? 0) > 0 && (
                  <div className="agent-filters">
                    <label className="field" htmlFor={subjectId}>
                      <span>Agent</span>
                      <select
                        id={subjectId}
                        className="agent-select"
                        value={subjectFilter}
                        onChange={(e) => {
                          setSubjectFilter(e.target.value);
                          void loadEvals(selectedOrg.org_id, tab, e.target.value);
                        }}
                      >
                        <option value="">All agents</option>
                        {(evalList?.subjects ?? []).map((s) => (
                          <option key={s} value={s}>{s}</option>
                        ))}
                      </select>
                    </label>
                  </div>
                )}

                {evalError && <Notice tone="error">{evalError}</Notice>}
                {evalList?.experiment_state === "missing" && (
                  <Notice tone="info">{`No MLflow ${evalList.experiment_name} experiment exists yet for this workspace.`}</Notice>
                )}
                {evalList?.experiment_state === "deleted" && (
                  <Notice tone="info">{`The MLflow ${evalList.experiment_name} experiment for this workspace is soft-deleted.`}</Notice>
                )}
                {evalList?.mixed_subjects && (
                  <Notice tone="info">Runs below span multiple agents. Filter by agent before comparing score trends.</Notice>
                )}
                {evalList?.truncated && (
                  <Notice tone="info">Run history was capped at the most recent runs.</Notice>
                )}

                {evalLoading ? (
                  <p role="status">Loading evaluation metrics…</p>
                ) : evalList && evalList.runs.length > 0 ? (
                  <>
                    <DriftTrendChart runs={evalTrendRuns} title={primaryChartTitle} />
                    <table className="people-table">
                      <thead>
                        <tr>
                          <th scope="col">{tab === "agents" ? "Agent / Version" : "Run"}</th>
                          <th scope="col">Status</th>
                          <th scope="col">Primary</th>
                          <th scope="col">Delta</th>
                          <th scope="col">Metrics</th>
                          <th scope="col">Params / Tags</th>
                          <th scope="col">Started</th>
                        </tr>
                      </thead>
                      <tbody>
                        {evalList.runs.map((run) => (
                          <tr key={run.run_id}>
                            <td>
                              {tab === "agents" ? (
                                <>
                                  <strong>{run.subject ?? "—"}</strong>
                                  <div className="muted">{versionPair({ prompt_version: run.version, baseline_version: run.baseline_version })}</div>
                                </>
                              ) : (
                                <strong>{run.run_name ?? run.run_id}</strong>
                              )}
                              {run.warnings.map((w) => (
                                <div key={w} className="muted"><small>{w}</small></div>
                              ))}
                            </td>
                            <td>
                              <span className={outcomeClass(run.incomplete ? "inconclusive" : run.status === "FINISHED" ? "pass" : run.status)}>
                                {run.incomplete ? (run.status === "FINISHED" ? "Partial" : run.status) : run.status}
                              </span>
                            </td>
                            <td>
                              <div>{formatScore(run.primary_metric_value)}</div>
                              {run.primary_metric_name && <small className="muted">{run.primary_metric_name}</small>}
                            </td>
                            <td>{formatDelta(run.delta)}</td>
                            <td>
                              {Object.entries(run.metrics).slice(0, 6).map(([k, v]) => (
                                <div key={k}><small>{k}: <strong>{v.toFixed(2)}</strong></small></div>
                              ))}
                              {run.metrics_truncated && <small className="muted">Additional metrics omitted (cap 60).</small>}
                            </td>
                            <td>
                              {Object.entries({ ...run.params, ...run.tags }).slice(0, 5).map(([k, v]) => (
                                <div key={k}><small className="muted">{k}: {v}</small></div>
                              ))}
                            </td>
                            <td>{formatTime(run.start_time)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </>
                ) : evalList && evalList.experiment_state === "active" ? (
                  <p className="muted">No evaluation runs found in {evalList.experiment_name}.</p>
                ) : null}
              </>
            )}

            <p className="muted">
              CI quality gate scores (<code>scripts/quality_gate.py</code> / <code>eval_gate.py</code>) are repo-level deterministic checks on static fixtures and are not per-organization. Customer prompts, answers, rationales, traces, and documents are withheld under platform privacy policy.
            </p>
          </section>

          {tab === "drift" && (reportLoading || reportError || report) && (
            <section className="workflow-panel" aria-label="Per-case score comparison">
              <h3>Per-case numeric score diff</h3>
              {reportLoading && <p role="status">Loading evaluation report…</p>}
              {reportError && <Notice tone="error">{reportError}</Notice>}
              {report && (
                <div className="page-stack">
                  <p className="muted">
                    Run <code>{report.run.run_id}</code> · {report.run.prompt_name ?? "—"} {versionPair(report.run)} · Mean {formatScore(report.run.mean_score)} (Δ {formatDelta(report.run.mean_delta)}) · Pass rate {formatScore(report.run.pass_rate)}
                    {report.pending_review !== null ? ` · ${report.pending_review} unreviewed skipped` : ""}
                  </p>
                  <Notice tone="info">Case questions, answers, and judge rationales are withheld from the platform console to protect tenant data.</Notice>
                  {report.reasons.length > 0 && (
                    <Notice tone={report.run.outcome === "regression" ? "error" : "info"}>
                      {report.reasons.join(" ")}
                    </Notice>
                  )}
                  {report.resolved_models.length > 0 && (
                    <p className="muted">
                      Resolved model(s): {report.resolved_models.join(", ")}
                      {report.resolved_judge_models.length > 0 ? ` · Judge: ${report.resolved_judge_models.join(", ")}` : ""}
                    </p>
                  )}
                  {report.cases.length === 0 ? (
                    <p className="muted">This evaluation report contains no case rows.</p>
                  ) : (
                    <table className="people-table">
                      <thead>
                        <tr>
                          <th scope="col">Case ID</th>
                          <th scope="col">Match</th>
                          <th scope="col">Current</th>
                          <th scope="col">Baseline</th>
                          <th scope="col">Delta</th>
                        </tr>
                      </thead>
                      <tbody>
                        {report.cases.map((c) => (
                          <tr key={c.case_id}>
                            <td><code>{c.case_id.slice(0, 12)}</code></td>
                            <td>
                              <span className={`document-state ${c.match === "paired" ? "" : "document-state--draft"}`}>
                                {c.match === "paired" ? "Paired" : c.match === "current_only" ? "Current only" : "Baseline only"}
                              </span>
                            </td>
                            <td>{formatScore(c.current_score)}</td>
                            <td>{formatScore(c.baseline_score)}</td>
                            <td>{formatDelta(c.delta)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )}
                </div>
              )}
            </section>
          )}
        </div>
      ) : (
        <div className="page-stack">
          <div className="agent-chips" role="tablist" aria-label="Platform evaluation sections">
            <button
              type="button"
              role="tab"
              aria-selected={topTab === "organizations"}
              className="agent-chip"
              onClick={() => setTopTab("organizations")}
            >
              Organizations
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={topTab === "ci-gate"}
              className="agent-chip"
              onClick={() => {
                setTopTab("ci-gate");
                void loadCiGate(ciBranchFilter, ciStatusFilter);
              }}
            >
              CI gate
            </button>
          </div>

          {topTab === "ci-gate" ? (
            <div className="page-stack">
              <section className="workflow-panel" aria-label="CI quality gate results">
                <header className="agent-detail__head">
                  <div>
                    <h2>CI quality gate</h2>
                    <p className="muted">
                      Deterministic repo-level checks (scorers, guardrails, retrieval, RAG faithfulness, and agent tool-call correctness) posted by GitHub Actions after passing.
                    </p>
                  </div>
                  {ciGate?.latest && (
                    <span className={outcomeClass(ciGate.latest.status === "pass" ? "pass" : "regression")}>
                      Latest: {ciGate.latest.status}
                    </span>
                  )}
                </header>

                <div className="agent-filters">
                  <label className="field" htmlFor={ciBranchId}>
                    <span>Branch</span>
                    <input
                      id={ciBranchId}
                      value={ciBranchFilter}
                      placeholder="main"
                      onChange={(e) => setCiBranchFilter(e.target.value)}
                    />
                  </label>
                  <label className="field" htmlFor={ciStatusId}>
                    <span>Status</span>
                    <select
                      id={ciStatusId}
                      className="agent-select"
                      value={ciStatusFilter}
                      onChange={(e) => {
                        setCiStatusFilter(e.target.value);
                        void loadCiGate(ciBranchFilter, e.target.value);
                      }}
                    >
                      <option value="">All statuses</option>
                      <option value="pass">pass</option>
                      <option value="fail">fail</option>
                    </select>
                  </label>
                  <Button variant="secondary" disabled={ciLoading} onClick={() => void loadCiGate(ciBranchFilter, ciStatusFilter)}>
                    Apply filters
                  </Button>
                  {ciGate && ciGate.suite_names.length > 0 && (
                    <label className="field" htmlFor={ciSuiteId}>
                      <span>Trend suite</span>
                      <select
                        id={ciSuiteId}
                        className="agent-select"
                        value={ciTrendSuite}
                        onChange={(e) => setCiTrendSuite(e.target.value)}
                      >
                        {ciGate.suite_names.map((name) => (
                          <option key={name} value={name}>{name}</option>
                        ))}
                      </select>
                    </label>
                  )}
                </div>

                {ciError && <Notice tone="error">{ciError}</Notice>}
                {ciGate?.truncated && <Notice tone="info">Showing the most recent CI quality gate runs.</Notice>}

                {ciLoading && !ciGate ? (
                  <p role="status">Loading CI quality gate history…</p>
                ) : !ciGate || !ciGate.latest ? (
                  <Notice tone="info">No CI quality gate runs recorded yet. Configure CI_GATE_INGEST_URL and CI_GATE_INGEST_TOKEN to publish reports from GitHub Actions.</Notice>
                ) : (
                  <div className="page-stack">
                    <p className="muted">
                      Latest commit <code>{ciGate.latest.git_sha.slice(0, 8)}</code> on <strong>{ciGate.latest.branch}</strong>
                      {ciGate.latest.github_run_id ? ` · Run #${ciGate.latest.github_run_id}` : ""} · {formatTime(ciGate.latest.created_at)}
                    </p>

                    <table className="people-table">
                      <thead>
                        <tr>
                          <th scope="col">Suite</th>
                          <th scope="col">Status</th>
                          <th scope="col">Duration</th>
                          <th scope="col">Metrics</th>
                          <th scope="col">Notes / Failures</th>
                        </tr>
                      </thead>
                      <tbody>
                        {ciGate.latest.suites.map((suite) => (
                          <tr key={suite.name}>
                            <td><strong>{suite.name}</strong></td>
                            <td>
                              <span className={outcomeClass(suite.status === "pass" ? "pass" : "regression")}>
                                {suite.status}
                              </span>
                            </td>
                            <td>{suite.seconds.toFixed(2)}s</td>
                            <td>
                              {Object.entries(suite.metrics).sort(([a], [b]) => a.localeCompare(b)).map(([k, v]) => (
                                <div key={k}><small>{k}: <strong>{v}</strong></small></div>
                              ))}
                            </td>
                            <td>
                              {suite.failures.map((f) => <div key={f}><small><strong>Failure:</strong> {f}</small></div>)}
                              {suite.notes.slice(0, 3).map((n) => <div key={n} className="muted"><small>{n}</small></div>)}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>

                    <DriftTrendChart
                      runs={ciTrendRuns}
                      title={`CI ${ciTrendSuite} trend (${CI_PRIMARY_METRICS[ciTrendSuite] ?? "primary metric"})`}
                    />

                    <h3>Run history</h3>
                    <table className="people-table">
                      <thead>
                        <tr>
                          <th scope="col">Commit</th>
                          <th scope="col">Branch</th>
                          <th scope="col">Status</th>
                          <th scope="col">Suites</th>
                          <th scope="col">GitHub Run</th>
                          <th scope="col">Recorded</th>
                        </tr>
                      </thead>
                      <tbody>
                        {ciGate.runs.map((run) => (
                          <tr key={run.id}>
                            <td><code>{run.git_sha.slice(0, 8)}</code></td>
                            <td>{run.branch}</td>
                            <td>
                              <span className={outcomeClass(run.status === "pass" ? "pass" : "regression")}>
                                {run.status}
                              </span>
                            </td>
                            <td>{run.suites.filter((s) => s.status === "pass").length} / {run.suites.length} passed</td>
                            <td>{run.github_run_id ?? "—"}</td>
                            <td>{formatTime(run.created_at)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>
            </div>
          ) : (
            <div className="page-stack">
              <div className="agent-chips" aria-label="Platform drift summary">
                <span className="document-state">{totals.policies} tracked policies</span>
                <span className="document-state">{totals.orgsWithPolicies} orgs with policies</span>
                <span className={`document-state ${totals.regressions > 0 ? "document-state--draft" : ""}`}>{totals.regressions} regressions</span>
                <span className={`document-state ${totals.inconclusive > 0 ? "document-state--draft" : ""}`}>{totals.inconclusive} inconclusive</span>
              </div>

              <section className="workflow-panel" aria-label="Organizations drift overview">
                <h2>Organizations</h2>
                {loading && !overview ? (
                  <p role="status">Loading organization drift status…</p>
                ) : !overview || overview.organizations.length === 0 ? (
                  <p className="muted">No organizations found.</p>
                ) : (
                  <table className="people-table">
                    <thead>
                      <tr>
                        <th scope="col">Organization</th>
                        <th scope="col">Policies</th>
                        <th scope="col">Regressions</th>
                        <th scope="col">Inconclusive</th>
                        <th scope="col">Passing</th>
                        <th scope="col">Lowest mean</th>
                        <th scope="col">Worst delta</th>
                        <th scope="col">Last eval</th>
                        <th scope="col"><span className="sr-only">Actions</span></th>
                      </tr>
                    </thead>
                    <tbody>
                      {overview.organizations.map((org) => (
                        <tr key={org.org_id}>
                          <td>
                            <strong>{org.name ?? org.org_id}</strong>
                            <div className="muted">{org.is_platform ? "Shared platform workspace" : org.org_id}</div>
                          </td>
                          <td>{org.policies}{org.gated_policies > 0 ? <div className="muted">{org.gated_policies} gated</div> : null}</td>
                          <td>
                            {org.regressions > 0 ? (
                              <span className="document-state document-state--draft">{org.regressions}</span>
                            ) : (
                              <span className="muted">0</span>
                            )}
                          </td>
                          <td>{org.inconclusive}</td>
                          <td>{org.passing}</td>
                          <td>{formatScore(org.lowest_mean_score)}</td>
                          <td>{formatDelta(org.worst_delta)}</td>
                          <td>{formatTime(org.last_eval_at)}</td>
                          <td className="people-table__actions">
                            <Button variant="secondary" onClick={() => openOrg(org)}>Inspect evaluations</Button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </section>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
