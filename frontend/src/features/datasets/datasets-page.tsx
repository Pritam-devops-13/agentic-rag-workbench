"use client";

import { ArrowLeft, CheckCircle2, Play, Plus, RefreshCw, Sparkles, Trash2, Upload } from "lucide-react";
import { useCallback, useEffect, useId, useMemo, useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { PageHeading } from "@/components/ui/page-heading";
import { apiRequest, ApiError } from "@/lib/api";
import type {
  EvalDatasetDetail,
  EvalDatasetOptions,
  EvalDatasetRecord,
  EvalDatasetSummary,
  EvalOnboardingResult,
  EvalPolicy,
  EvalSchedule,
  Job,
  SyncDatasetResponse
} from "@/lib/types";

type Tab = "datasets" | "policies";
type RecordFilter = "all" | "needs_review" | "reviewed";
type NoticeState = { tone: "success" | "error" | "info"; text: string } | null;

function messageOf(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error) return error.message;
  return "Request failed.";
}

function formatScore(value: number | null): string {
  return value === null ? "—" : value.toFixed(2);
}

function formatDelta(value: number | null): string {
  if (value === null) return "—";
  const prefix = value > 0 ? "+" : "";
  return `${prefix}${value.toFixed(2)}`;
}

function formatTime(value: string | null): string {
  if (!value) return "—";
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleString();
}

export default function DatasetsPage() {
  const [tab, setTab] = useState<Tab>("datasets");
  const [datasets, setDatasets] = useState<EvalDatasetSummary[]>([]);
  const [policies, setPolicies] = useState<EvalPolicy[]>([]);
  const [options, setOptions] = useState<EvalDatasetOptions | null>(null);
  const [selectedName, setSelectedName] = useState<string | null>(null);
  const [detail, setDetail] = useState<EvalDatasetDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<NoticeState>(null);

  // Create dataset form
  const [newName, setNewName] = useState("");
  const [newPrompt, setNewPrompt] = useState("");
  const [newPurpose, setNewPurpose] = useState("prompt_evaluation");

  // Trace sync / starter version controls
  const [starterVersion, setStarterVersion] = useState("v3");
  const [traceMaxResults, setTraceMaxResults] = useState(200);

  // Detail view state
  const [filter, setFilter] = useState<RecordFilter>("all");
  const [editingId, setEditingId] = useState<string | null>(null);
  const [caseQuestion, setCaseQuestion] = useState("");
  const [caseAnswer, setCaseAnswer] = useState("");
  const [caseNeedsReview, setCaseNeedsReview] = useState(false);
  const [importFormat, setImportFormat] = useState<"csv" | "jsonl">("csv");
  const [importContent, setImportContent] = useState("");
  const [importNeedsReview, setImportNeedsReview] = useState(false);
  const [confirmDeleteRecord, setConfirmDeleteRecord] = useState<string | null>(null);

  // Policy form
  const [policyPrompt, setPolicyPrompt] = useState("");
  const [policyDataset, setPolicyDataset] = useState("");
  const [policyGate, setPolicyGate] = useState(true);
  const [policySchedule, setPolicySchedule] = useState<EvalSchedule>("off");
  const [policyModel, setPolicyModel] = useState("");
  const [confirmDeletePolicy, setConfirmDeletePolicy] = useState<string | null>(null);

  const createNameId = useId();
  const createPromptId = useId();
  const createPurposeId = useId();
  const caseQuestionId = useId();
  const caseAnswerId = useId();
  const importFormatId = useId();
  const importTextId = useId();
  const starterSelectId = useId();
  const policyPromptId = useId();
  const policyDatasetId = useId();
  const policyScheduleId = useId();
  const policyModelId = useId();

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [dsList, policyList, opts] = await Promise.all([
        apiRequest<EvalDatasetSummary[]>("/eval/datasets"),
        apiRequest<EvalPolicy[]>("/eval/datasets/policies"),
        apiRequest<EvalDatasetOptions>("/eval/datasets/options")
      ]);
      setDatasets(dsList);
      setPolicies(policyList);
      setOptions(opts);
      if (opts.starter_versions.length) {
        setStarterVersion((current) =>
          opts.starter_versions.includes(current)
            ? current
            : opts.starter_versions[opts.starter_versions.length - 1]
        );
      }
    } catch (error) {
      setNotice({ tone: "error", text: messageOf(error) });
    } finally {
      setLoading(false);
    }
  }, []);

  const openDataset = useCallback(async (name: string) => {
    setSelectedName(name);
    setDetailLoading(true);
    setEditingId(null);
    setConfirmDeleteRecord(null);
    setCaseQuestion("");
    setCaseAnswer("");
    setCaseNeedsReview(false);
    try {
      const result = await apiRequest<EvalDatasetDetail>(`/eval/datasets/${encodeURIComponent(name)}`);
      setDetail(result);
    } catch (error) {
      setDetail(null);
      setNotice({ tone: "error", text: messageOf(error) });
    } finally {
      setDetailLoading(false);
    }
  }, []);

  useEffect(() => {
    let active = true;
    void Promise.all([
      apiRequest<EvalDatasetSummary[]>("/eval/datasets"),
      apiRequest<EvalPolicy[]>("/eval/datasets/policies"),
      apiRequest<EvalDatasetOptions>("/eval/datasets/options")
    ])
      .then(([dsList, policyList, opts]) => {
        if (!active) return;
        setDatasets(dsList);
        setPolicies(policyList);
        setOptions(opts);
        if (opts.starter_versions.length) {
          setStarterVersion((current) =>
            opts.starter_versions.includes(current)
              ? current
              : opts.starter_versions[opts.starter_versions.length - 1]
          );
        }
      })
      .catch((error: unknown) => {
        if (!active) return;
        setNotice({ tone: "error", text: messageOf(error) });
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  const filteredRecords = useMemo(() => {
    const records = detail?.records ?? [];
    if (filter === "needs_review") return records.filter((r) => r.needs_review);
    if (filter === "reviewed") return records.filter((r) => !r.needs_review);
    return records;
  }, [detail, filter]);

  async function handleOnboard() {
    setBusy("onboarding");
    setNotice(null);
    try {
      const result = await apiRequest<EvalOnboardingResult>("/eval/datasets/onboarding", { method: "POST" });
      setNotice({
        tone: "success",
        text: `Workspace ready (${result.workspace})${result.review_queue_name ? ` with review queue "${result.review_queue_name}".` : "."}`
      });
      await loadAll();
    } catch (error) {
      setNotice({ tone: "error", text: messageOf(error) });
    } finally {
      setBusy(null);
    }
  }

  async function handleTraceSync() {
    setBusy("trace-sync");
    setNotice(null);
    try {
      const result = await apiRequest<SyncDatasetResponse>("/eval/datasets/trace-sync", {
        method: "POST",
        body: JSON.stringify({ dataset_name: "production-regression-queue", max_results: traceMaxResults })
      });
      setNotice({
        tone: "success",
        text: `Queued ${result.record_count} failed production trace(s) into "${result.dataset_name}".`
      });
      await loadAll();
      if (selectedName === result.dataset_name) {
        await openDataset(result.dataset_name);
      }
    } catch (error) {
      setNotice({ tone: "error", text: messageOf(error) });
    } finally {
      setBusy(null);
    }
  }

  async function handleCreateDataset(event: FormEvent) {
    event.preventDefault();
    const trimmed = newName.trim();
    if (!trimmed) return;
    setBusy("create-dataset");
    setNotice(null);
    try {
      const created = await apiRequest<EvalDatasetSummary>("/eval/datasets", {
        method: "POST",
        body: JSON.stringify({
          name: trimmed,
          prompt_name: newPrompt.trim() || null,
          purpose: newPurpose.trim() || "prompt_evaluation"
        })
      });
      setNewName("");
      setNewPrompt("");
      setNotice({ tone: "success", text: `Created dataset "${created.name}".` });
      await loadAll();
      await openDataset(created.name);
    } catch (error) {
      setNotice({ tone: "error", text: messageOf(error) });
    } finally {
      setBusy(null);
    }
  }

  function startEdit(record: EvalDatasetRecord) {
    setEditingId(record.record_id);
    setCaseQuestion(record.question);
    setCaseAnswer(record.expected_answer);
    setCaseNeedsReview(record.needs_review);
    setConfirmDeleteRecord(null);
  }

  function clearCaseEditor() {
    setEditingId(null);
    setCaseQuestion("");
    setCaseAnswer("");
    setCaseNeedsReview(false);
  }

  async function handleSaveCase(event: FormEvent) {
    event.preventDefault();
    if (!detail || !caseQuestion.trim()) return;
    setBusy("save-case");
    setNotice(null);
    try {
      const path = editingId
        ? `/eval/datasets/${encodeURIComponent(detail.dataset.name)}/records/${encodeURIComponent(editingId)}`
        : `/eval/datasets/${encodeURIComponent(detail.dataset.name)}/records`;
      await apiRequest<EvalDatasetRecord>(path, {
        method: editingId ? "PUT" : "POST",
        body: JSON.stringify({
          question: caseQuestion.trim(),
          expected_answer: caseAnswer.trim(),
          needs_review: caseNeedsReview
        })
      });
      setNotice({
        tone: "success",
        text: editingId ? "Updated evaluation case." : "Added evaluation case."
      });
      clearCaseEditor();
      await Promise.all([openDataset(detail.dataset.name), loadAll()]);
    } catch (error) {
      setNotice({ tone: "error", text: messageOf(error) });
    } finally {
      setBusy(null);
    }
  }

  async function handleApproveCase(record: EvalDatasetRecord) {
    if (!detail) return;
    if (!record.expected_answer.trim()) {
      startEdit(record);
      setCaseNeedsReview(false);
      setNotice({ tone: "info", text: "Add your organization's expected answer before approving this case." });
      return;
    }
    setBusy(`approve:${record.record_id}`);
    setNotice(null);
    try {
      await apiRequest<EvalDatasetRecord>(
        `/eval/datasets/${encodeURIComponent(detail.dataset.name)}/records/${encodeURIComponent(record.record_id)}`,
        {
          method: "PUT",
          body: JSON.stringify({
            question: record.question,
            expected_answer: record.expected_answer,
            needs_review: false,
            variables: record.variables,
            source_id: record.source_id
          })
        }
      );
      setNotice({ tone: "success", text: "Approved case for evaluation." });
      await Promise.all([openDataset(detail.dataset.name), loadAll()]);
    } catch (error) {
      setNotice({ tone: "error", text: messageOf(error) });
    } finally {
      setBusy(null);
    }
  }

  async function handleDeleteCase(recordId: string) {
    if (!detail) return;
    setBusy(`delete:${recordId}`);
    setNotice(null);
    try {
      await apiRequest<void>(
        `/eval/datasets/${encodeURIComponent(detail.dataset.name)}/records/${encodeURIComponent(recordId)}`,
        { method: "DELETE" }
      );
      setConfirmDeleteRecord(null);
      if (editingId === recordId) clearCaseEditor();
      setNotice({ tone: "success", text: "Deleted evaluation case." });
      await Promise.all([openDataset(detail.dataset.name), loadAll()]);
    } catch (error) {
      setNotice({ tone: "error", text: messageOf(error) });
    } finally {
      setBusy(null);
    }
  }

  async function handleImport(event: FormEvent) {
    event.preventDefault();
    if (!detail || !importContent.trim()) return;
    setBusy("import");
    setNotice(null);
    try {
      const result = await apiRequest<{ dataset: EvalDatasetSummary; imported_count: number }>(
        `/eval/datasets/${encodeURIComponent(detail.dataset.name)}/import`,
        {
          method: "POST",
          body: JSON.stringify({
            format: importFormat,
            content: importContent,
            default_needs_review: importNeedsReview
          })
        }
      );
      setImportContent("");
      setNotice({ tone: "success", text: `Imported ${result.imported_count} case(s) into "${result.dataset.name}".` });
      await Promise.all([openDataset(detail.dataset.name), loadAll()]);
    } catch (error) {
      setNotice({ tone: "error", text: messageOf(error) });
    } finally {
      setBusy(null);
    }
  }

  async function handleImportStarter() {
    if (!detail) return;
    setBusy("import-starter");
    setNotice(null);
    try {
      const result = await apiRequest<{ dataset: EvalDatasetSummary; imported_count: number }>(
        `/eval/datasets/${encodeURIComponent(detail.dataset.name)}/import-starter`,
        {
          method: "POST",
          body: JSON.stringify({ dataset_version: starterVersion })
        }
      );
      setNotice({
        tone: "info",
        text: `Imported ${result.imported_count} starter question(s) without platform answers. Review and add your expected answers before promoting.`
      });
      await Promise.all([openDataset(detail.dataset.name), loadAll()]);
    } catch (error) {
      setNotice({ tone: "error", text: messageOf(error) });
    } finally {
      setBusy(null);
    }
  }

  async function handleSavePolicy(event: FormEvent) {
    event.preventDefault();
    const promptName = policyPrompt.trim();
    if (!promptName || !policyDataset) return;
    setBusy("save-policy");
    setNotice(null);
    try {
      const saved = await apiRequest<EvalPolicy>(
        `/eval/datasets/policies/${encodeURIComponent(promptName)}`,
        {
          method: "PUT",
          body: JSON.stringify({
            dataset_name: policyDataset,
            gate_enabled: policyGate,
            evaluation_schedule: policySchedule,
            model: policyModel.trim() || null
          })
        }
      );
      setNotice({ tone: "success", text: `Saved evaluation policy for prompt "${saved.prompt_name}".` });
      await loadAll();
    } catch (error) {
      setNotice({ tone: "error", text: messageOf(error) });
    } finally {
      setBusy(null);
    }
  }

  async function handleDeletePolicy(promptName: string) {
    setBusy(`delete-policy:${promptName}`);
    setNotice(null);
    try {
      await apiRequest<void>(`/eval/datasets/policies/${encodeURIComponent(promptName)}`, { method: "DELETE" });
      setConfirmDeletePolicy(null);
      setNotice({ tone: "success", text: `Deleted policy for "${promptName}".` });
      await loadAll();
    } catch (error) {
      setNotice({ tone: "error", text: messageOf(error) });
    } finally {
      setBusy(null);
    }
  }

  async function handleRunEvalJob(policy: EvalPolicy) {
    setBusy(`run:${policy.prompt_name}`);
    setNotice(null);
    try {
      const params: Record<string, string> = {
        prompt_name: policy.prompt_name,
        dataset_name: policy.dataset_name,
        dataset_id: policy.dataset_id
      };
      if (policy.model) params.model = policy.model;
      const job = await apiRequest<Job>("/jobs", {
        method: "POST",
        body: JSON.stringify({ type: "eval.prompt", params })
      });
      setNotice({
        tone: "success",
        text: `Queued evaluation job ${job.job_id} for "${policy.prompt_name}" on "${policy.dataset_name}".`
      });
    } catch (error) {
      setNotice({ tone: "error", text: messageOf(error) });
    } finally {
      setBusy(null);
    }
  }

  function editPolicy(policy: EvalPolicy) {
    setPolicyPrompt(policy.prompt_name);
    setPolicyDataset(policy.dataset_name);
    setPolicyGate(policy.gate_enabled);
    setPolicySchedule(policy.evaluation_schedule);
    setPolicyModel(policy.model ?? "");
    setTab("policies");
  }

  return (
    <div className="page-stack">
      <PageHeading
        title="Evaluation datasets"
        description="Manage your organization's reviewed ground-truth datasets, trace review queue, prompt promotion gates, and scheduled evaluations."
        actions={
          <>
            <Button variant="secondary" onClick={() => void handleOnboard()} disabled={busy !== null} icon={<Sparkles size={16} />}>
              {busy === "onboarding" ? "Preparing…" : "Initialize review queue"}
            </Button>
            <Button variant="secondary" onClick={() => void loadAll()} disabled={loading || busy !== null} icon={<RefreshCw className={loading ? "spin" : ""} size={16} />}>
              Refresh
            </Button>
          </>
        }
      />

      {notice && <Notice tone={notice.tone} onDismiss={() => setNotice(null)}>{notice.text}</Notice>}
      {options && !options.judge_configured && (
        <Notice tone="info">No judge model is configured on this server (PROMPT_DRIFT_JUDGE_MODEL). You can manage datasets now, and configure the judge model before running evaluations.</Notice>
      )}

      <div className="agent-chips" role="tablist" aria-label="Evaluation management sections">
        <button type="button" role="tab" aria-selected={tab === "datasets"} className="agent-chip" onClick={() => setTab("datasets")}>
          Datasets <span className="agent-chip__count">{datasets.length}</span>
        </button>
        <button type="button" role="tab" aria-selected={tab === "policies"} className="agent-chip" onClick={() => setTab("policies")}>
          Policies &amp; schedules <span className="agent-chip__count">{policies.length}</span>
        </button>
      </div>

      {tab === "datasets" ? (
        selectedName ? (
          <div className="page-stack">
            <div>
              <Button variant="ghost" onClick={() => { setSelectedName(null); setDetail(null); }} icon={<ArrowLeft size={16} />}>
                Back to datasets
              </Button>
            </div>

            {detailLoading ? (
              <p role="status">Loading dataset…</p>
            ) : detail ? (
              <>
                <section className="workflow-panel" aria-label={`Dataset ${detail.dataset.name}`}>
                  <header className="agent-detail__head">
                    <div>
                      <h2>{detail.dataset.name}</h2>
                      <p className="muted">
                        {detail.dataset.prompt_name ? `Prompt: ${detail.dataset.prompt_name} · ` : ""}
                        Purpose: {detail.dataset.purpose ?? "prompt_evaluation"}
                      </p>
                    </div>
                    <span className="agent-detail__chips">
                      <span className="document-state">{detail.dataset.reviewed_records} reviewed</span>
                      <span className={`document-state ${detail.dataset.pending_review > 0 ? "document-state--draft" : ""}`}>
                        {detail.dataset.pending_review} needs review
                      </span>
                    </span>
                  </header>

                  <div className="agent-filters">
                    <div className="agent-chips" role="group" aria-label="Filter evaluation cases">
                      {(["all", "needs_review", "reviewed"] as const).map((key) => (
                        <button key={key} type="button" className="agent-chip" aria-pressed={filter === key} onClick={() => setFilter(key)}>
                          {key === "all" ? "All" : key === "needs_review" ? "Needs review" : "Reviewed"}
                        </button>
                      ))}
                    </div>
                    {options && options.starter_versions.length > 0 && (
                      <div className="agent-filters">
                        <label className="sr-only" htmlFor={starterSelectId}>Starter question version</label>
                        <select id={starterSelectId} className="agent-select" value={starterVersion} onChange={(e) => setStarterVersion(e.target.value)}>
                          {options.starter_versions.map((ver) => (
                            <option key={ver} value={ver}>Starter {ver}</option>
                          ))}
                        </select>
                        <Button variant="secondary" onClick={() => void handleImportStarter()} disabled={busy !== null}>
                          {busy === "import-starter" ? "Importing…" : "Import starter questions"}
                        </Button>
                      </div>
                    )}
                  </div>

                  {filteredRecords.length === 0 ? (
                    <p className="muted">No cases match this filter yet.</p>
                  ) : (
                    <table className="people-table">
                      <thead>
                        <tr>
                          <th scope="col">Question</th>
                          <th scope="col">Expected answer</th>
                          <th scope="col">Status</th>
                          <th scope="col"><span className="sr-only">Actions</span></th>
                        </tr>
                      </thead>
                      <tbody>
                        {filteredRecords.map((record) => (
                          <tr key={record.record_id || record.question}>
                            <td>
                              <div>{record.question}</div>
                              {record.judge_rationale && <small className="muted">{record.judge_rationale}</small>}
                              {record.production_response && <small className="muted">Prod response: {record.production_response}</small>}
                            </td>
                            <td>{record.expected_answer || <span className="muted">Missing expected answer</span>}</td>
                            <td>
                              <span className={`document-state ${record.needs_review ? "document-state--draft" : ""}`}>
                                {record.needs_review ? "Needs review" : "Reviewed"}
                              </span>
                            </td>
                            <td className="people-table__actions">
                              {record.needs_review && (
                                <Button
                                  variant="secondary"
                                  disabled={busy !== null}
                                  icon={<CheckCircle2 size={15} />}
                                  aria-label={`Approve case ${record.record_id}`}
                                  onClick={() => void handleApproveCase(record)}
                                >
                                  Approve
                                </Button>
                              )}
                              <Button variant="ghost" disabled={busy !== null} onClick={() => startEdit(record)}>Edit</Button>
                              {confirmDeleteRecord === record.record_id ? (
                                <span role="group" aria-label={`Confirm delete case ${record.record_id}`}>
                                  <Button variant="danger" disabled={busy !== null} onClick={() => void handleDeleteCase(record.record_id)}>Confirm</Button>
                                  <Button variant="ghost" onClick={() => setConfirmDeleteRecord(null)}>Cancel</Button>
                                </span>
                              ) : (
                                <Button
                                  variant="ghost"
                                  disabled={busy !== null || !record.record_id}
                                  icon={<Trash2 size={15} />}
                                  aria-label={`Delete case ${record.record_id}`}
                                  onClick={() => setConfirmDeleteRecord(record.record_id)}
                                >
                                  Delete
                                </Button>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )}
                </section>

                <section className="workflow-panel" aria-label={editingId ? "Edit evaluation case" : "Add evaluation case"}>
                  <h3>{editingId ? "Edit evaluation case" : "Add evaluation case"}</h3>
                  <form className="page-stack" onSubmit={(e) => void handleSaveCase(e)}>
                    <label className="field" htmlFor={caseQuestionId}>
                      <span>Question</span>
                      <textarea id={caseQuestionId} rows={2} required value={caseQuestion} onChange={(e) => setCaseQuestion(e.target.value)} />
                    </label>
                    <label className="field" htmlFor={caseAnswerId}>
                      <span>Expected answer</span>
                      <textarea id={caseAnswerId} rows={3} required={!caseNeedsReview} value={caseAnswer} onChange={(e) => setCaseAnswer(e.target.value)} />
                    </label>
                    <label>
                      <input type="checkbox" checked={caseNeedsReview} onChange={(e) => setCaseNeedsReview(e.target.checked)} />{" "}
                      Keep marked as needs review (excluded from evaluations until approved)
                    </label>
                    <div>
                      <Button type="submit" disabled={busy !== null || !caseQuestion.trim()}>
                        {editingId ? "Save case" : "Add case"}
                      </Button>{" "}
                      {editingId && <Button type="button" variant="ghost" onClick={clearCaseEditor}>Cancel edit</Button>}
                    </div>
                  </form>
                </section>

                <section className="workflow-panel" aria-label="Import evaluation cases">
                  <h3>Import cases (CSV or JSONL)</h3>
                  <p className="muted">
                    Upload or paste up to {options?.max_import_rows ?? 500} rows. CSV requires a <code>question</code> header; optional columns: <code>expected_answer</code>, <code>variables</code>, <code>needs_review</code>.
                  </p>
                  <form className="page-stack" onSubmit={(e) => void handleImport(e)}>
                    <label className="field" htmlFor={importFormatId}>
                      <span>Format</span>
                      <select id={importFormatId} className="agent-select" value={importFormat} onChange={(e) => setImportFormat(e.target.value as "csv" | "jsonl")}>
                        <option value="csv">CSV</option>
                        <option value="jsonl">JSONL</option>
                      </select>
                    </label>
                    <label className="field" htmlFor={importTextId}>
                      <span>Data</span>
                      <textarea
                        id={importTextId}
                        rows={5}
                        placeholder={importFormat === "csv" ? "question,expected_answer\nWhat is our refund window?,30 days" : '{"question":"What is our refund window?","expected_answer":"30 days"}'}
                        value={importContent}
                        onChange={(e) => setImportContent(e.target.value)}
                      />
                    </label>
                    <label>
                      <input type="checkbox" checked={importNeedsReview} onChange={(e) => setImportNeedsReview(e.target.checked)} />{" "}
                      Mark imported rows as needs review
                    </label>
                    <div>
                      <Button type="submit" disabled={busy !== null || !importContent.trim()} icon={<Upload size={15} />}>
                        {busy === "import" ? "Importing…" : "Import cases"}
                      </Button>
                    </div>
                  </form>
                </section>
              </>
            ) : null}
          </div>
        ) : (
          <div className="page-stack">
            <section className="workflow-panel" aria-label="Create dataset">
              <h2>Create dataset</h2>
              <form className="agent-filters" onSubmit={(e) => void handleCreateDataset(e)}>
                <label className="field" htmlFor={createNameId}>
                  <span>Dataset name</span>
                  <input id={createNameId} value={newName} onChange={(e) => setNewName(e.target.value)} placeholder="qa-org-v1" pattern="^[a-z][a-z0-9_-]{1,62}$" required />
                </label>
                <label className="field" htmlFor={createPromptId}>
                  <span>Prompt name (optional)</span>
                  <input id={createPromptId} value={newPrompt} onChange={(e) => setNewPrompt(e.target.value)} placeholder="qa" pattern="^[a-z][a-z0-9_-]{1,62}$" />
                </label>
                <label className="field" htmlFor={createPurposeId}>
                  <span>Purpose</span>
                  <input id={createPurposeId} value={newPurpose} onChange={(e) => setNewPurpose(e.target.value)} />
                </label>
                <Button type="submit" disabled={busy !== null || !newName.trim()} icon={<Plus size={15} />}>
                  Create dataset
                </Button>
              </form>
            </section>

            <section className="workflow-panel" aria-label="Datasets list">
              <header className="agent-detail__head">
                <h2>Organization datasets</h2>
                <div className="agent-filters">
                  <label className="sr-only" htmlFor="trace-max-results">Max traces to scan</label>
                  <input
                    id="trace-max-results"
                    type="number"
                    min={1}
                    max={1000}
                    value={traceMaxResults}
                    onChange={(e) => setTraceMaxResults(Number(e.target.value) || 200)}
                    className="agent-select"
                    aria-label="Max traces to scan"
                  />
                  <Button variant="secondary" onClick={() => void handleTraceSync()} disabled={busy !== null}>
                    {busy === "trace-sync" ? "Scanning traces…" : "Pull failed traces"}
                  </Button>
                </div>
              </header>

              {loading && datasets.length === 0 ? (
                <p role="status">Loading datasets…</p>
              ) : datasets.length === 0 ? (
                <div className="agent-empty">
                  <p className="muted">No evaluation datasets in your workspace yet. Create one above or initialize your review queue.</p>
                </div>
              ) : (
                <table className="people-table">
                  <thead>
                    <tr>
                      <th scope="col">Dataset</th>
                      <th scope="col">Prompt</th>
                      <th scope="col">Reviewed</th>
                      <th scope="col">Needs review</th>
                      <th scope="col"><span className="sr-only">Actions</span></th>
                    </tr>
                  </thead>
                  <tbody>
                    {datasets.map((ds) => (
                      <tr key={ds.dataset_id}>
                        <td><strong>{ds.name}</strong><div className="muted">{ds.purpose ?? "prompt_evaluation"}</div></td>
                        <td>{ds.prompt_name ?? "—"}</td>
                        <td>{ds.reviewed_records} / {ds.total_records}</td>
                        <td>
                          {ds.pending_review > 0 ? (
                            <span className="document-state document-state--draft">{ds.pending_review} pending</span>
                          ) : (
                            <span className="muted">0</span>
                          )}
                        </td>
                        <td className="people-table__actions">
                          <Button variant="secondary" onClick={() => void openDataset(ds.name)}>Open</Button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </section>
          </div>
        )
      ) : (
        <div className="page-stack">
          <section className="workflow-panel" aria-label="Configure evaluation policy">
            <h2>Configure prompt policy</h2>
            <p className="muted">
              Policies override global promotion dataset defaults for this organization and pin both the dataset name and ID so ground truth changes cannot silently slip past the gate.
            </p>
            <form className="page-stack" onSubmit={(e) => void handleSavePolicy(e)}>
              <div className="agent-filters">
                <label className="field" htmlFor={policyPromptId}>
                  <span>Prompt name</span>
                  <input id={policyPromptId} value={policyPrompt} onChange={(e) => setPolicyPrompt(e.target.value)} placeholder="qa" pattern="^[a-z][a-z0-9_-]{1,62}$" required />
                </label>
                <label className="field" htmlFor={policyDatasetId}>
                  <span>Dataset</span>
                  <select id={policyDatasetId} className="agent-select" value={policyDataset} onChange={(e) => setPolicyDataset(e.target.value)} required>
                    <option value="">Select dataset…</option>
                    {datasets.map((ds) => (
                      <option key={ds.dataset_id} value={ds.name}>{ds.name}</option>
                    ))}
                  </select>
                </label>
                <label className="field" htmlFor={policyScheduleId}>
                  <span>Schedule</span>
                  <select id={policyScheduleId} className="agent-select" value={policySchedule} onChange={(e) => setPolicySchedule(e.target.value as EvalSchedule)}>
                    {(options?.schedules ?? ["off", "daily", "weekly"]).map((s) => (
                      <option key={s} value={s}>{s}</option>
                    ))}
                  </select>
                </label>
                <label className="field" htmlFor={policyModelId}>
                  <span>Model (optional)</span>
                  <select id={policyModelId} className="agent-select" value={policyModel} onChange={(e) => setPolicyModel(e.target.value)}>
                    <option value="">Default ({options?.default_model ?? "configured model"})</option>
                    {(options?.models ?? []).map((m) => (
                      <option key={m} value={m}>{m}</option>
                    ))}
                  </select>
                </label>
              </div>
              <label>
                <input type="checkbox" checked={policyGate} onChange={(e) => setPolicyGate(e.target.checked)} />{" "}
                Require a passing candidate evaluation before promoting this prompt
              </label>
              <div>
                <Button type="submit" disabled={busy !== null || !policyPrompt.trim() || !policyDataset}>
                  {busy === "save-policy" ? "Saving…" : "Save policy"}
                </Button>
              </div>
            </form>
          </section>

          <section className="workflow-panel" aria-label="Configured evaluation policies">
            <h2>Active policies</h2>
            {policies.length === 0 ? (
              <p className="muted">No organization-specific policies configured yet. Global platform defaults apply until you add one.</p>
            ) : (
              <table className="people-table">
                <thead>
                  <tr>
                    <th scope="col">Prompt</th>
                    <th scope="col">Dataset</th>
                    <th scope="col">Gate</th>
                    <th scope="col">Schedule</th>
                    <th scope="col">Last evaluation</th>
                    <th scope="col"><span className="sr-only">Actions</span></th>
                  </tr>
                </thead>
                <tbody>
                  {policies.map((policy) => (
                    <tr key={policy.prompt_name}>
                      <td><strong>{policy.prompt_name}</strong>{policy.model && <div className="muted">{policy.model}</div>}</td>
                      <td>{policy.dataset_name}</td>
                      <td>
                        <span className={`document-state ${policy.gate_enabled ? "" : "document-state--draft"}`}>
                          {policy.gate_enabled ? "Required" : "Disabled"}
                        </span>
                      </td>
                      <td>{policy.evaluation_schedule}{policy.next_run_at && <div className="muted">Next: {formatTime(policy.next_run_at)}</div>}</td>
                      <td>
                        {policy.last_eval_outcome ? (
                          <div>
                            <span className={`document-state ${policy.last_eval_outcome === "pass" || policy.last_eval_outcome === "baseline" ? "" : "document-state--draft"}`}>
                              {policy.last_eval_outcome}
                            </span>{" "}
                            <span className="muted">mean {formatScore(policy.last_eval_mean_score)} (Δ {formatDelta(policy.last_eval_delta)})</span>
                            <div className="muted">{formatTime(policy.last_eval_at)}</div>
                          </div>
                        ) : (
                          <span className="muted">Never run</span>
                        )}
                      </td>
                      <td className="people-table__actions">
                        <Button variant="secondary" disabled={busy !== null} icon={<Play size={15} />} onClick={() => void handleRunEvalJob(policy)}>
                          Run now
                        </Button>
                        <Button variant="ghost" disabled={busy !== null} onClick={() => editPolicy(policy)}>Edit</Button>
                        {confirmDeletePolicy === policy.prompt_name ? (
                          <span role="group" aria-label={`Confirm delete policy ${policy.prompt_name}`}>
                            <Button variant="danger" disabled={busy !== null} onClick={() => void handleDeletePolicy(policy.prompt_name)}>Confirm</Button>
                            <Button variant="ghost" onClick={() => setConfirmDeletePolicy(null)}>Cancel</Button>
                          </span>
                        ) : (
                          <Button variant="ghost" disabled={busy !== null} icon={<Trash2 size={15} />} onClick={() => setConfirmDeletePolicy(policy.prompt_name)}>
                            Delete
                          </Button>
                        )}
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
  );
}
