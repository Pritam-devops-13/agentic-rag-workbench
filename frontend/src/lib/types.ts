import type { Source } from "@/lib/sources";

export type User = {
  workos_id: string;
  tenant_id: string;
  role: string;
  /** Evaluated by the API, so the menu cannot disagree with what the server enforces. Missing means on. */
  features?: { documents?: boolean; observability?: boolean; access_admin?: boolean; agent_admin?: boolean; prompt_admin?: boolean; job_replay?: boolean; usage_admin?: boolean; budget_admin?: boolean };
  /** Set only for the platform supervisor, who signed in under the platform organization: no workspace, only the platform console. */
  platform?: { role: string; permissions: string[] } | null;
  email?: string;
  first_name?: string;
  last_name?: string;
};

export type Health = {
  status: "ok" | "degraded";
  mlflow_reachable: boolean;
  gateway_reachable: boolean;
};

export type DocumentRecord = {
  document_id: string;
  filename: string;
  size_bytes: number;
  chunk_count: number;
  latest_version: number;
  published_version: number | null;
  page_count: number | null;
  file_type: string | null;
  updated_at: string | null;
  created_at: string;
  /** The collection it is in (a workspace's, or a legacy one that is not in a workspace yet). */
  collection_id?: string;
  /** What an upload did: "created", "updated", "restored", or "unchanged" (these exact bytes were already the current version, so
   *  nothing was processed). Only on the answer to an upload. */
  change?: string | null;
  /** The version the upload is, or (when unchanged) already was. */
  version?: number | null;
  /** What the caller may do with this document. The server decides; the screen only shows what will work. */
  can?: { update: boolean; publish: boolean; delete: boolean };
};

export type VersionState = "draft" | "published" | "superseded" | "discarded" | "withdrawn";

export type DocumentVersion = {
  document_id: string;
  version: number;
  state: VersionState;
  filename: string;
  content_sha256: string;
  size_bytes: number;
  page_count: number | null;
  file_type: string | null;
  chunk_count: number;
  chunks_reused: number;
  chunks_embedded: number;
  original_stored: boolean;
  rolled_back_from: number | null;
  uploaded_by: string;
  uploaded_by_role: string | null;
  created_at: string;
  published_at: string | null;
  published_by: string | null;
  published_by_role: string | null;
  /** How the version was split into passages, in characters; null for a version written before the splitting was recorded. */
  chunk_size?: number | null;
  chunk_overlap?: number | null;
};

export type DocumentEvent = {
  seq: number;
  version: number | null;
  event: string;
  actor_id: string;
  actor_role: string | null;
  filename: string;
  created_at: string;
};

export type DiffChunk = { chunk_sha256: string; chunk_index: number; page_number: number | null; text: string };

export type VersionDiff = {
  document_id: string;
  from_version: number;
  to_version: number;
  removed: DiffChunk[];
  added: DiffChunk[];
  unchanged: number;
};

export type Conversation = {
  id: string;
  title: string;
  /** Which API its first turn came through. "documents": questions asked of the document library, listed on the Documents screen. */
  origin: "chat" | "agent" | "documents" | null;
  message_count: number;
  created_at: string;
  updated_at: string;
  owner_id: string;
  /** True once anyone besides the owner was given access. */
  shared: boolean;
  /** Only on a conversation someone else shared with the caller: who owns it, and what the caller may do with it. */
  owner_name?: string | null;
  owner_email?: string | null;
  my_role?: "viewer" | "editor" | null;
};

export type StoredMessage = {
  seq: number;
  role: "user" | "assistant";
  content: string;
  source: "chat" | "agent" | "documents";
  agent: string | null;
  metadata: Record<string, unknown>;
  created_at: string;
};

/** What the caller may do with a conversation. The server decides. */
export type ConversationCan = { write: boolean; share: boolean; rename: boolean };

export type ConversationDetail = {
  conversation: Conversation;
  can: ConversationCan;
  messages: StoredMessage[];
  has_earlier: boolean;
};

export type OrgMember = { user_id: string; name: string; email: string; role: string | null };

/** One role WorkOS knows. `assignable` is the server's word on whether it may be given as an organization role. */
export type AccessRole = { slug: string; name: string; resource_type: string; permissions: string[]; assignable: boolean };

export type AccessModel = {
  resource_types: Array<{ slug: string; parent: string | null }>;
  roles: AccessRole[];
  /** A count only; the screen never learns whose conversations they are. */
  shared_conversations: number | null;
};

/** A group of people in the organization (WorkOS AuthKit Groups). */
export type OrgGroup = { id: string; name: string; description: string };

/** What an administrator sees: the group and the user ids in it. */
export type OrgGroupOverview = OrgGroup & { member_ids: string[] };

export type SharedWithGroup = { group_id: string; name: string | null; role: "viewer" | "editor" };

export type SharedWith = { user_id: string; name: string | null; email: string | null; role: "viewer" | "editor" };

export type ChatMessage = {
  id: string;
  role: "user" | "assistant";
  content: string;
  pending?: boolean;
  /** An answer that arrived by streaming in this visit and is still being paced onto the screen (not one opened from history). */
  live?: boolean;
  /** Its place in the saved conversation, once it is saved: what a bookmark of a question points at. Unsaved messages have none. */
  seq?: number;
  /** What the answer is doing before its first word, when it says (searching the web). */
  status?: string;
  /** The stream ended or broke with no final event (`done`, `error`, `blocked`), after part of the answer had arrived: the page cannot tell it is whole. */
  cutOff?: boolean;
  /** The pages a web-searched answer cites, listed under it. */
  sources?: Source[];
  meta?: { model?: string; total_tokens?: number; /** What was sent to the model and what it wrote, when the provider reported the split. */ input_tokens?: number | null; output_tokens?: number | null; /** The reply style it was asked for, and any of its settings the model would not take. */ style?: string | null; ignored?: string[]; latency_s?: number; cached?: boolean; /** "empty" (no text came back), "length" (cut off at the cap) or "interrupted" (the stream broke off after part of it was shown); null for a whole answer. `output_cap` is the cap it was asked for. */ incomplete?: "empty" | "length" | "interrupted" | null; output_cap?: number | null; /** Set when the answer was made with a web search: how many searches ran, and whether the search itself failed. */ web_search?: { searches: number; failed: boolean } | null; /** How many personal details in the question were replaced before the model saw it. */ input_redacted?: number | null };
};

export type ApprovalMode = "risk" | "always" | "never";

export type PendingApproval = {
  thread_id: string;
  workflow_kind: "standalone" | "agent" | "supervisor";
  agent?: string | null;
  tool?: string | null;
  tool_input: string;
  proposed_action: string;
  question: string;
  risk_level: string;
  risk_explanation?: string;
  allowed_decisions: string[];
  tool_input_redacted?: boolean;
  allow_empty_edit?: boolean;
};

export type ChatAgentResponse = {
  agent: string;
  model: string;
  task_type: string;
  routing_model: string | null;
  routing_source: string;
  routing_tokens: number;
  final_answer: string;
  trace: string[];
  retry_count: number;
  total_tokens: number;
  /** Seconds the whole run took (absent on an older API). */
  latency_s?: number | null;
  /** The MLflow trace of the run, when the API recorded one. */
  trace_id?: string | null;
  /** The reply style the person asked for; null or absent when the agent answered as its author made it. */
  style?: string | null;
  /** Only for a registry agent: the agents that handled the question, in order, and the version each ran. */
  agent_chain?: string[] | null;
  agent_versions?: Record<string, number> | null;
  /** The registry prompts the answer was made with, by name (the agent's stage prompts, such as agent_step). */
  prompt_versions?: Record<string, string> | null;
  conversation_id?: string | null;
  message_seq?: number | null;
  history_saved?: boolean | null;
  /** The pages the run's web searches cited, and how many searches it made; absent when it made none. */
  sources?: Source[] | null;
  web_searches?: number | null;
  /** How many personal details in the question were replaced before the agent saw it; absent when none. */
  input_redactions?: number | null;
  /** Human-in-the-loop pause state when a tool call awaits approval. */
  status?: "completed" | "awaiting_approval" | "rejected" | "failed";
  thread_id?: string | null;
  pending_approval?: PendingApproval | null;
};

export type HandoffMode = "none" | "model" | "fixed";

/** An agent defined in the MLflow registry (GET /agents). */
export type RegistryAgent = {
  name: string;
  description: string;
  /** The version that runs: the production one. */
  version: number;
  handoff_mode: HandoffMode;
  handoffs: string[];
  tools: string[];
  model: string | null;
  /** "organization" for an agent this organization defined, "platform" for one every organization shares. */
  source: "organization" | "platform";
  model_id: string | null;
  /** The workspace this agent belongs to. Absent or null for a built-in (or legacy) agent, which belongs to no workspace. */
  project_id?: string | null;
  project_name?: string | null;
  /** The version waiting on staging, when the list says so (the detail always does, in its versions). */
  staging_version?: number | null;
  /** When the live version was written (ISO time), when the API says; absent or null otherwise. */
  updated_at?: string | null;
  /** How tool calls are gated for human approval ("risk" | "always" | "never"). */
  approval_mode?: ApprovalMode;
};

export type EvaluationMetrics = {
  n: number;
  scored: number;
  failures: number;
  mean_score: number | null;
  pass_rate: number | null;
  mean_tokens: number;
  mean_steps: number;
};

/** The latest evaluation of one agent version against the version that was live at the time. */
export type AgentEvaluation = {
  baseline_version: number | null;
  finished_at: string;
  planned: number;
  candidate: EvaluationMetrics;
  baseline: EvaluationMetrics | null;
  delta: number | null;
  wins: number;
  losses: number;
  ties: number;
  /** Said when it was measured (a lower score, more failures, a small sample). Never blocks anything. */
  warnings: string[];
  /** Said now: the live version or a stage prompt has moved since, so the score describes something else. */
  out_of_date: string[];
  run_id: string | null;
  experiment_id: string | null;
  job_id: string | null;
};

/** How a version was last made live: ``overridden`` is a version let through the evaluation gate with a reason; ``ungated`` is one
 *  promoted while the gate was off (``reasons`` is then what the gate would have said). */
export type AgentPromotion = { outcome: string; mode: string; at: string; by?: string | null; reasons: string[]; override_reason?: string | null };

/** Whether a version that is not live yet would pass the server's evaluation gate if it were promoted now. Only present while the
 *  gate is on, and only for a version that promoting would gate (one newer than the live version). */
export type AgentGate = { passed: boolean; reasons: string[] };

export type RegistryAgentVersion = { version: number; production: boolean; staging: boolean; evaluation?: AgentEvaluation | null; promotion?: AgentPromotion | null; gate?: AgentGate | null };

export type RegistryAgentDetail = RegistryAgent & {
  instructions: string;
  max_steps: number;
  /** Generation settings of this version; null (or absent on an older API) means the platform default. */
  max_tokens?: number | null;
  top_p?: number | null;
  temperature?: number | null;
  /** False for a platform agent: it can be run and read, and replaced by one of the organization's own. */
  editable: boolean;
  versions: RegistryAgentVersion[];
  warnings: string[];
  /** "require_eval" when the server refuses to make a version live without a good evaluation (or a recorded reason); absent on an
   *  older API, which never gates. */
  promotion_gate?: "warn" | "require_eval";
};

/** What an administrator writes for a new agent, or a new version of one. */
export type AgentDraft = {
  description: string;
  instructions: string;
  model: string | null;
  tools: string[];
  handoffs: string[];
  handoff_mode: HandoffMode;
  max_steps: number;
  /** Generation settings; null means the platform default. */
  max_tokens: number | null;
  top_p: number | null;
  temperature: number | null;
  approval_mode?: ApprovalMode;
};

export type AgentOptions = {
  tools: Array<{ name: string; description: string; effect?: string }>;
  models: string[];
  limits: { max_steps: number; instructions_chars: number; agents_per_organization: number };
};

/** A prompt template in the MLflow registry (GET /prompts): Jinja text with {{ variables }}. */
export type PromptSummary = {
  name: string;
  description: string;
  /** The version that runs: the production one, as a number and as the label people see (v3). */
  version: number;
  label: string;
  variables: string[];
  /** "organization" for a template this organization wrote, "platform" for one every organization shares. */
  source: "organization" | "platform";
  /** When the live version was written, when the API says. */
  updated_at?: string | null;
};

export type PromptVersion = { version: number; label: string; production: boolean; staging: boolean; description: string; template: string; variables: string[] };

export type PromptDetail = PromptSummary & {
  template: string;
  /** False for a platform template: it can be read and run, and replaced by one of the organization's own. */
  editable: boolean;
  versions: PromptVersion[];
  /** Tenant/platform promotion gate status for this template. */
  gate_enabled?: boolean;
  gate_dataset?: string | null;
  /** True when a tenant override of a gated platform prompt waits on staging before replacing production. */
  override_pending?: boolean;
};

export type EvalDatasetSummary = {
  dataset_id: string;
  name: string;
  prompt_name: string | null;
  purpose: string | null;
  total_records: number;
  reviewed_records: number;
  pending_review: number;
  tags: Record<string, string>;
};

export type EvalDatasetRecord = {
  record_id: string;
  question: string;
  expected_answer: string;
  needs_review: boolean;
  variables: Record<string, string>;
  tags: Record<string, string>;
  production_response: string | null;
  judge_score: number | null;
  judge_rationale: string | null;
  source_id: string | null;
  trace_id: string | null;
};

export type EvalDatasetDetail = {
  dataset: EvalDatasetSummary;
  records: EvalDatasetRecord[];
};

export type EvalSchedule = "off" | "daily" | "weekly";

export type EvalPolicy = {
  prompt_name: string;
  dataset_id: string;
  dataset_name: string;
  gate_enabled: boolean;
  evaluation_schedule: EvalSchedule;
  model: string | null;
  last_eval_job_id: string | null;
  last_eval_run_id: string | null;
  last_eval_outcome: string | null;
  last_eval_mean_score: number | null;
  last_eval_delta: number | null;
  last_eval_at: string | null;
  next_run_at: string | null;
  updated_by: string;
  updated_at: string;
};

export type EvalDatasetOptions = {
  schedules: EvalSchedule[];
  models: string[];
  default_model: string;
  max_import_bytes: number;
  max_import_rows: number;
  starter_versions: string[];
  judge_configured: boolean;
};

export type EvalOnboardingResult = {
  workspace: string;
  review_queue_name: string | null;
  review_queue_id: string | null;
};

export type SyncDatasetResponse = {
  dataset_name: string;
  dataset_id: string;
  record_count: number;
};

export type PlatformDriftPolicy = {
  tenant_id: string;
  prompt_name: string;
  dataset_id: string;
  dataset_name: string;
  gate_enabled: boolean;
  evaluation_schedule: string;
  model: string | null;
  last_eval_job_id: string | null;
  last_eval_run_id: string | null;
  last_eval_outcome: string | null;
  last_eval_mean_score: number | null;
  last_eval_delta: number | null;
  last_eval_at: string | null;
  next_run_at: string | null;
};

export type PlatformDriftOrgSummary = {
  org_id: string;
  name: string | null;
  is_platform: boolean;
  policies: number;
  gated_policies: number;
  scheduled_policies: number;
  passing: number;
  regressions: number;
  inconclusive: number;
  baseline: number;
  never_run: number;
  lowest_mean_score: number | null;
  worst_delta: number | null;
  last_eval_at: string | null;
};

export type PlatformDriftOverview = {
  organizations: PlatformDriftOrgSummary[];
  policies: PlatformDriftPolicy[];
  names_complete: boolean;
  judge_configured: boolean;
  truncated: boolean;
};

export type DriftRunSummary = {
  run_id: string;
  run_name: string | null;
  status: string;
  start_time: string | null;
  end_time: string | null;
  mode: string | null;
  outcome: string | null;
  prompt_name: string | null;
  prompt_version: number | null;
  baseline_version: number | null;
  model: string | null;
  baseline_model: string | null;
  judge_model: string | null;
  dataset_name: string | null;
  dataset_id: string | null;
  dataset_digest: string | null;
  git_sha: string | null;
  drift_series: string | null;
  mean_score: number | null;
  pass_rate: number | null;
  mean_delta: number | null;
  pass_rate_delta: number | null;
  cases: number | null;
  paired_cases: number | null;
  added_cases: number | null;
  removed_cases: number | null;
  current_tokens: number | null;
  baseline_tokens: number | null;
};

export type DriftRunList = {
  org_id: string;
  org_name: string | null;
  workspace: string;
  experiment_state: "active" | "missing" | "deleted";
  runs: DriftRunSummary[];
  prompts: string[];
  datasets: string[];
  mixed_datasets: boolean;
  mixed_models: boolean;
  truncated: boolean;
};

export type DriftCaseComparison = {
  case_id: string;
  match: "paired" | "current_only" | "baseline_only";
  current_score: number | null;
  baseline_score: number | null;
  delta: number | null;
};

export type OrgEvalKind = "agents" | "judge" | "scorers" | "retrieval";

export type OrgEvalRunSummary = {
  run_id: string;
  run_name: string | null;
  kind: OrgEvalKind;
  status: string;
  start_time: string | null;
  end_time: string | null;
  subject: string | null;
  version: number | null;
  baseline_version: number | null;
  primary_metric_name: string | null;
  primary_metric_value: number | null;
  delta: number | null;
  incomplete: boolean;
  metrics: Record<string, number>;
  params: Record<string, string>;
  tags: Record<string, string>;
  warnings: string[];
  metrics_truncated: boolean;
};

export type OrgEvalRunList = {
  org_id: string;
  org_name: string | null;
  workspace: string;
  kind: OrgEvalKind;
  experiment_name: string;
  experiment_state: "active" | "missing" | "deleted";
  runs: OrgEvalRunSummary[];
  subjects: string[];
  mixed_subjects: boolean;
  truncated: boolean;
};

export type CiGateSuiteResult = {
  name: string;
  status: "pass" | "fail" | "skipped";
  metrics: Record<string, number>;
  failures: string[];
  notes: string[];
  seconds: number;
};

export type CiGateRun = {
  id: number;
  git_sha: string;
  branch: string;
  status: "pass" | "fail";
  suites: CiGateSuiteResult[];
  github_run_id: string | null;
  created_at: string;
};

export type CiGateListResponse = {
  latest: CiGateRun | null;
  runs: CiGateRun[];
  suite_names: string[];
  truncated: boolean;
};

export type DriftRunReport = {
  org_id: string;
  org_name: string | null;
  workspace: string;
  run: DriftRunSummary;
  previous_run_id: string | null;
  pending_review: number | null;
  reasons: string[];
  resolved_models: string[];
  resolved_judge_models: string[];
  cases: DriftCaseComparison[];
};

export type PromptDraft = { template: string; description: string };

export type PromptOptions = { limits: { template_chars: number; description_chars: number; templates_per_organization: number } };

export type PromptPreview = { rendered_prompt: string; variables: string[]; missing: string[] };

export type PromptDeleted = { name: string; versions_deleted: number; platform_template_now_used: boolean };

export type AgentDeleted = { name: string; versions_deleted: number; referenced_by: string[]; platform_agent_now_used: boolean };

export type HitlProposeResponse = {
  thread_id: string;
  status: string;
  risk_level: string;
  proposed_action: string;
  question?: string | null;
  allowed_decisions: string[];
  final_answer?: string | null;
  replayed: boolean;
};

export type HitlResumeResponse = {
  thread_id: string;
  status: string;
  final_answer: string;
  replayed: boolean;
  risk_level?: string | null;
  workflow_kind?: string;
  pending_approval?: PendingApproval | null;
  total_tokens?: number;
  trace_id?: string | null;
  conversation_id?: string | null;
  message_seq?: number | null;
};

export type HitlCheckpoint = {
  step: number;
  checkpoint_id: string;
  parent_checkpoint_id?: string | null;
  next: string[];
  status?: string | null;
  risk_level?: string | null;
  approval_decision?: string | null;
};

export type HitlHistoryResponse = {
  thread_id: string;
  checkpoints: HitlCheckpoint[];
};

export type JobState = "PENDING" | "QUEUED" | "RUNNING" | "RETRY_WAIT" | "COMPLETED" | "FAILED" | "CANCELLED";

export type Job = {
  job_id: string;
  type: string;
  title: string | null;
  state: JobState;
  attempt: number;
  max_attempts: number;
  /** `stage` is what a worker reports while RUNNING; `done`/`total`/`percent` appear when it can count. */
  progress: { stage?: string; done?: number; total?: number; percent?: number; detail?: string };
  result: Record<string, unknown> | null;
  error: { code?: string; message?: string } | null;
  cancel_requested: boolean;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  version: number;
};

export type RagAnswer = {
  answer: string;
  model: string;
  citations: Array<{
    chunk_id: string;
    filename: string;
    location: string;
    excerpt: string;
    score: number;
    page_number: number | null;
    version: number | null;
    /** The document the passage came from; null when the retrieval index has no provenance for it. */
    document_id?: string | null;
    /** Whether the answer refers to this passage by its number. Absent on an answer from before the server said so. */
    cited?: boolean;
  }>;
  corpus_seq: number | null;
  /** Only when the question asked to be saved: whether it was (false: the answer is shown, not kept), and the conversation it is in. */
  history_saved?: boolean | null;
  conversation_id?: string | null;
  message_seq?: number | null;
  /** The reply style it was written in (null: the standard answer), what the model would not take of it ("top_p", "temperature",
   *  "max_tokens"), the length limit in force, and why the answer is not whole ("empty": no text came back, "length": it stopped
   *  at the limit). */
  style?: string | null;
  style_ignored?: string[] | null;
  output_cap?: number | null;
  incomplete?: string | null;
  /** A follow-up as it was understood once the conversation was taken into account (the question itself is never replaced), the
   *  files the search was limited to because the conversation had been looking in them, and whether those held nothing relevant so
   *  every file was searched. All absent for a question that needed none of it. */
  understood_as?: string | null;
  searched_in?: string[] | null;
  focus_missed?: boolean | null;
  /** True when other documents joined the answer besides the conversation's own, because they matched the question too. */
  widened?: boolean | null;
  /** How many passages the search found but the person's minimum match set aside; absent when none were. */
  set_aside?: number | null;
  /** What the answer used. Null when the provider reported no usage (not zero), absent on a server from before it said so. */
  input_tokens?: number | null;
  output_tokens?: number | null;
  total_tokens?: number | null;
  latency_s?: number | null;
  /** US dollars; null when the model has no configured price. */
  cost_usd?: number | null;
};

/** A question the person bookmarked in one conversation: where it is (`seq`) and enough of it to recognise. */
export type Bookmark = { seq: number; excerpt: string; created_at: string };

/** The limits and defaults the server will accept for splitting a document and for searching (GET /rag/retrieval-options). The screen
 *  reads them instead of keeping its own copy: src/ai_engineer_lab/core/splitting.py says why these limits. */
export type RetrievalOptions = {
  chunk_size_default: number;
  chunk_size_min: number;
  chunk_size_max: number;
  chunk_overlap_default: number;
  /** The most overlap, as a share of the passage length (0.25 is a quarter). */
  max_overlap_share: number;
  recommended_overlap_min: number;
  recommended_overlap_max: number;
  chars_per_token: number;
  top_k_default: number;
  top_k_max: number;
};
