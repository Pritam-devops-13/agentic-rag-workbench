from __future__ import annotations

import json
import os
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal, TypeVar
from urllib.parse import quote_plus

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from ai_engineer_lab.core.pricing import ModelPrice
from ai_engineer_lab.core.splitting import MAX_CHUNK_SIZE, MIN_CHUNK_SIZE, problem_with

BlockedTopic = Literal["terrorism", "explosives", "profanity"]


def _default_blocked_topics() -> list[BlockedTopic]:
    return ["terrorism", "explosives", "profanity"]


class TenantQuota(BaseModel):
    """One organization's limits; a field left out keeps the default for every organization."""

    daily_tokens: int | None = Field(default=None, ge=0)
    requests_per_minute: int | None = Field(default=None, ge=0)
    max_concurrent: int | None = Field(default=None, ge=0)


# The providers whose gateway passthrough route carries the provider's own search tool (clients/web_search.py).
WEB_SEARCH_PROVIDERS = ("anthropic", "openai")


class GatewayEndpoint(BaseModel):
    """One model served through the MLflow AI Gateway, created at bootstrap (docs/llm_gateway.md).

    Provider-neutral on purpose: ``provider``, ``auth_config`` and the secret fields are handed to MLflow as they are,
    so any provider MLflow supports needs only an entry here. API keys never sit in the JSON: ``secret_env`` names the
    environment variable that holds each one."""

    name: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    provider: str = Field(default="openai", min_length=1)
    model: str = Field(min_length=1)
    api_base: str | None = None
    auth_config: dict[str, Any] = Field(default_factory=dict)
    # Fixed, non-sensitive secret fields (a local server that ignores its key).
    secret_value: dict[str, str] = Field(default_factory=dict)
    # Secret field -> name of the environment variable holding it, read when the secret is created.
    secret_env: dict[str, str] = Field(default_factory=dict)
    # Suffix of the secret and model-definition names (defaults to the provider).
    connection: str | None = None
    # What the provider allows this model per minute, as its console shows it (docs/provider_limits.md): requests, input plus
    # output tokens together (OpenAI), and input and output tokens separately (Anthropic). 0 = that figure is not enforced. Set
    # them a little *under* the console's (80% is a start): the provider's account is shared with anything else that uses it, and
    # the count here lags a streamed answer until it ends. Checked before each call (clients/provider_limits.py); never sent to MLflow.
    rpm: int = Field(default=0, ge=0)
    tpm: int = Field(default=0, ge=0)
    input_tpm: int = Field(default=0, ge=0)
    output_tpm: int = Field(default=0, ge=0)
    # Lets this model search the web (docs/web_search.md): a person can switch it on for a chat question, and an agent may use the
    # ``web_search`` tool. The provider runs the search; the call goes through the gateway's passthrough route, so only providers
    # with such a route and a search tool are accepted (``WEB_SEARCH_PROVIDERS``). Off unless set. Never sent to MLflow.
    web_search: bool = False

    @property
    def has_limits(self) -> bool:
        return any((self.rpm, self.tpm, self.input_tpm, self.output_tpm))

    @model_validator(mode="after")
    def _has_credentials(self) -> GatewayEndpoint:
        if not self.secret_value and not self.secret_env:
            raise ValueError("an endpoint needs secret_value or secret_env")
        return self

    @model_validator(mode="after")
    def _web_search_provider(self) -> GatewayEndpoint:
        if self.web_search and self.provider not in WEB_SEARCH_PROVIDERS:
            raise ValueError(
                f"web_search is supported for {', '.join(WEB_SEARCH_PROVIDERS)} models, not {self.provider!r}"
            )
        return self

    @property
    def resource_name(self) -> str:
        return f"{self.name}-{self.connection or self.provider}"

    @property
    def effective_auth_config(self) -> dict[str, Any]:
        return {**self.auth_config, **({"api_base": self.api_base} if self.api_base else {})}


def parse_str_list(
    value: Any, *, lowercase: bool = False, none_means_empty: bool = False
) -> Any:
    """Parse a JSON list or comma/whitespace-separated string into a list of strings."""
    if not isinstance(value, str):
        return value
    text = value.strip()
    if text.startswith("["):
        return json.loads(text)
    normalized = text.lower() if lowercase else text
    items = [part for part in normalized.replace(",", " ").split() if part]
    if none_means_empty and items == ["none"]:
        return []
    return items


class QADatasetSyncTarget(BaseModel):
    workspace: str = Field(min_length=1)
    dataset_version: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    dataset_name: str | None = None
    prompt_name: str = "qa"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=os.environ.get("AI_LAB_ENV_FILE", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
        # A blank line (``LLM_PRICING=``, as .env.example has) means "not set": the default applies. Without this a blank
        # list or JSON setting is an error, though docker compose already treats a blank as unset.
        env_ignore_empty=True,
    )

    environment: str = "local"
    data_dir: Path = Path("data")
    # Server-to-server address for a containerized UI; browser redirects use auth_api_url.
    internal_api_url: str | None = None
    ollama_base_url: str = "http://host.docker.internal:11434/v1"
    ollama_model: str = "llama3.2:1b"
    mlflow_tracking_uri: str = "file:./mlruns"

    # Prompt templates: "mlflow" reads the MLflow Prompt Registry (the source of truth); "seed" reads the
    # YAML under prompts/seed/ and exists for tests and CI, which must not touch a live MLflow.
    prompt_backend: Literal["mlflow", "seed"] = "mlflow"
    # The MLflow workspace holding the prompts every organization shares; an organization's own workspace
    # is looked at first.
    prompt_platform_workspace: str = "default"
    # How long a loaded prompt is reused before the registry is asked again (also how long a promoted alias
    # takes to reach every worker).
    prompt_cache_ttl_seconds: float = Field(default=30.0, ge=0)
    # Opt-in promotion gates for named templates, using a reviewed dataset in the template's own MLflow workspace.
    prompt_promotion_datasets: dict[str, str] = Field(default_factory=dict)
    qa_dataset_sync_targets: list[QADatasetSyncTarget] = Field(default_factory=list)
    prompt_drift_judge_model: str = ""
    prompt_drift_min_score: float = Field(default=0.6, ge=0, le=1)
    prompt_drift_max_drop: float = Field(default=0.05, ge=0, le=1)
    prompt_drift_min_cases: int = Field(default=5, ge=1)
    prompt_drift_max_cases: int = Field(default=100, ge=1)
    # Comma-separated seed prompts that bootstrap moves to their newest version once per release (prompts/seeding.py).
    # The default is the prompts the built-in agent's code supplies variables for, so a release carries its own changes
    # to them. Templates and agents are content an administrator manages, so none of those is here. Empty turns it off.
    prompt_seed_promote: str = "agent_router,agent_answer,agent_answer_plain,agent_answer_tool,agent_step,agent_supervisor_select"
    # How an agent step is asked of the model (graphs/step_protocol.py PROTOCOLS). "json" works with any model;
    # a model with native tool calling can get a protocol of its own.
    agent_step_protocol: str = "json"

    # MLflow AI Gateway's OpenAI-compatible API. ``llm_model`` is a gateway
    # endpoint name, not the upstream Ollama model name.
    llm_base_url: str = "http://localhost:5000/gateway/mlflow/v1"
    llm_api_key: str = "mlflow-gateway"
    llm_model: str = "local-llama32"
    llm_endpoints: list[str] = Field(default_factory=lambda: ["local-llama32"])
    llm_gateway_workspace: str = "default"
    # How long one model call may go without an answer before the client gives up on it (the OpenAI client's read timeout; the
    # connect timeout stays 5 s). For a streamed answer it is the gap between two chunks, for any other call the wait for the whole
    # reply. The client tries a call LLM_MAX_RETRIES + 1 times (it retries a timeout too), so a call that never answers ties up its
    # run for at most that many times this (6 minutes by default). Without it the client's own default applies, 600 s, which with
    # its own two retries is 30 minutes in all. A timeout is told to the person as "the model is not answering" (503), like any
    # other model that does not answer. Raise it only for a model that is slow to start its reply (a thinking model asked something
    # that takes minutes of thought, without streaming).
    llm_timeout_seconds: float = Field(default=180.0, gt=0, le=3600)
    # How many times the model client tries a call again after a failed attempt (a timeout, a connection that failed, a 429 or a
    # 5xx), on top of the first. One, not the client's own two: somebody is usually waiting, a third try of a model that is down
    # only costs more minutes, and an agent run and a job each retry on their own account above this (docs/llm_gateway.md). Each
    # attempt is counted, so the multiplier is visible: provider_attempts_total over provider_calls_total.
    llm_max_retries: int = Field(default=1, ge=0, le=5)
    # A model that keeps failing is called less, not more (clients/provider_health.py): after this many calls in a row that got
    # no answer (a timeout, a connection that failed, a 5xx; not a 429 or a 4xx, which are answers) the model is left alone for
    # LLM_BREAKER_OPEN_SECONDS and every call to it is refused at once as "not answering" (503), while the other models go on. Per
    # model and per process. 0 turns the breaker off.
    llm_breaker_failures: int = Field(default=5, ge=0)
    # How long an open breaker leaves the model alone (give or take a quarter, so replicas do not all test it in the same moment).
    # After that one call is let through to see if it answers; if it does the breaker closes, if not it opens again.
    llm_breaker_open_seconds: float = Field(default=30.0, gt=0, le=600)
    # Whether the gateway endpoints keep a trace of every call (the Logs tab of an endpoint in MLflow). Off, because the endpoints are
    # shared by every organization and live in one workspace: their traces would hold every organization's prompts and answers
    # together. Each organization's own conversations are recorded in its own workspace instead (docs/chat_reply_style.md).
    llm_gateway_tracing: bool = False
    # The models bootstrap creates in the gateway. Empty: one endpoint named ``llm_model`` for the Ollama server above.
    # Add the names to ``llm_endpoints`` (and point ``llm_model`` and the role models at them) to use them.
    llm_gateway_endpoints: list[GatewayEndpoint] = Field(default_factory=list)
    # Dynamic /chat/agent routing. Unset specialist endpoints fall back to
    # llm_model, so single-endpoint deployments keep working unchanged.
    llm_router_model: str | None = None
    llm_tool_model: str | None = None
    llm_code_model: str | None = None
    llm_general_model: str | None = None

    azure_openai_endpoint: str | None = None
    azure_openai_api_key: SecretStr | None = None
    azure_openai_deployment: str | None = None
    azure_openai_api_version: str | None = None

    enable_real_llm_tests: bool = False

    # WorkOS AuthKit. Enable explicitly after configuring the WorkOS environment.
    auth_enabled: bool = False
    workos_api_key: SecretStr | None = None
    workos_client_id: str = ""
    workos_issuer: str = "https://api.workos.com"
    workos_audience: str | None = None
    workos_cookie_password: SecretStr | None = None
    workos_redirect_uri: str = "http://localhost:8000/auth/callback"
    workos_organization_id: str | None = None
    auth_api_url: str = "http://localhost:8000"
    auth_return_urls: list[str] = [
        "http://localhost:3000/app",
        "http://localhost:3000/app/chat",
        "http://localhost:3000/app/documents",
    ]
    auth_cookie_secure: bool = True
    auth_session_seconds: int = Field(default=28800, ge=60, le=604800)

    # Tenant document ingestion and retrieval.
    rag_max_file_bytes: int = Field(default=20 * 1024 * 1024, ge=1024)
    rag_max_extracted_chars: int = Field(default=2_000_000, ge=1000)
    # How documents are split when a person chooses nothing (core/splitting.py holds the limits and why). Applies to documents
    # uploaded afterwards; a person may choose their own on the Documents screen, within the same limits.
    rag_chunk_size: int = Field(default=1200, ge=MIN_CHUNK_SIZE, le=MAX_CHUNK_SIZE)
    rag_chunk_overlap: int = Field(default=150, ge=0)
    rag_top_k: int = Field(default=5, ge=1, le=20)
    # A new version is searched as soon as it is indexed (today's behaviour). With false it stays a draft until an
    # administrator publishes it (docs/document_versioning.md).
    rag_auto_publish: bool = True
    # A follow-up question in a Documents conversation is made to stand on its own (one short model call) and searched first in the
    # documents the conversation's recent answers cited, with any other document that matches too; nothing relevant in those
    # documents means everything the person may read is searched, as before (rag/thread_focus.py). False: every question is
    # searched across everything, on its own words.
    rag_thread_focus: bool = True
    # How much of a question a passage must cover (0 to 1: the share of the question's content words found in it) for the
    # conversation's documents to count as relevant to it, and for a passage from any other document to join the answer. Lower it
    # to stay in the thread longer and let weaker matches in, raise it to leave the thread sooner and be stricter.
    rag_focus_min_score: float = Field(default=0.3, ge=0, le=1)

    # Saved chat conversations (docs/chat_history.md).
    # Store the text as sent (a continued conversation needs it); true stores the redacted text instead.
    chat_history_redact_stored: bool = False
    chat_history_retention_days: float = Field(
        default=90.0, ge=0.0
    )  # 0 keeps conversations for ever
    chat_history_max_messages: int = Field(default=400, ge=2)
    # The longest reply a person's own (Custom) settings may ask for, in tokens. The presets set their own lengths.
    chat_max_output_tokens: int = Field(default=4096, ge=64, le=32_768)
    chat_history_max_message_chars: int = Field(default=20_000, ge=100)
    # How much of the earlier conversation an *agent* is shown. An agent run makes several model calls, each of
    # which carries it, so it is bounded more tightly than /chat's history.
    chat_history_agent_messages: int = Field(default=6, ge=0, le=40)
    chat_history_agent_chars: int = Field(default=6000, ge=0)
    # A new conversation is first titled with its opening question (so it has a name at once), then a short model-written
    # title replaces that in the background, as other chat products do. Off keeps the opening question as the title.
    chat_title_generation: bool = True
    # The gateway endpoint that writes titles; unset uses ``llm_model``. A small, cheap model is plenty.
    chat_title_model: str | None = None
    # Sharing a conversation with named colleagues through WorkOS resource roles (docs/conversation_sharing.md).
    # Off until the resource type, permissions and roles exist in the WorkOS dashboard; needs AUTH_ENABLED.
    conversation_sharing_enabled: bool = False
    conversation_max_shares: int = Field(default=20, ge=1, le=200)
    # Workspaces and collections (docs/permission_aware_rag.md): who may read which documents. Off until the resource
    # types (project, collection), their permissions and roles exist in the WorkOS dashboard; needs AUTH_ENABLED.
    # While off, no restricted collection can be created and /rag/query searches only the open ones.
    workspaces_enabled: bool = False
    workos_authz_timeout_seconds: float = Field(default=5.0, gt=0, le=60)
    # Human-in-the-loop approval threads (docs/hitl_time_travel.md). Time travel (history and rewind) needs a thread's
    # checkpoints; they are kept this long after the thread's last activity, then deleted and the thread marked
    # expired in the ledger. An approval nobody gave in that time expires unexecuted.
    hitl_time_travel_days: float = Field(default=7.0, gt=0)
    # How often the job relay (when deployed) and the API look for threads to expire.
    hitl_purge_every_seconds: float = Field(default=600.0, ge=1.0)
    hitl_purge_batch: int = Field(default=100, ge=1)
    # The ledger (who proposed, decided and rewound what) outlives the checkpoints; 0 keeps it for ever.
    hitl_ledger_retention_days: float = Field(default=0.0, ge=0.0)

    # Prices per model, to put a cost on every saved answer. JSON, for example
    #   LLM_PRICING={"gpt-4o":{"input_per_1k":0.0025,"output_per_1k":0.01},"local-llama32":{"input_per_1k":0,"output_per_1k":0}}
    # US dollars per 1,000 tokens, keyed by the model name as the gateway knows it. A model that is not listed has an
    # unknown cost (stored as NULL, never as 0); list local models with 0 to record them as free.
    llm_pricing: dict[str, ModelPrice] = Field(default_factory=dict)

    # The least output tokens a model gets from a reply style's length cap. JSON, for example
    #   LLM_MIN_OUTPUT_TOKENS={"Luna_model":8192}
    # A model that thinks before it writes spends the same cap on that hidden thinking, so a cap sized for the visible
    # answer (1024 for Precise, 2048 for Balanced and Creative) can be used up before a word is written: the person waits
    # and gets nothing, or an answer cut off mid-sentence. A cap is raised to this number, never lowered, and only for
    # the three presets: a number a person chose themselves with Custom is theirs. A model that is not listed keeps the
    # style's own cap. Thinking tokens are billed, so the number is also what one answer can cost at most.
    llm_min_output_tokens: dict[str, Annotated[int, Field(gt=0)]] = Field(default_factory=dict)

    # Web search (docs/web_search.md). Which models may search is set on each endpoint (``"web_search": true``); these are the limits.
    # The most searches one question may make (the provider's own cap on one call), how long a search call may take, and how many
    # times one agent run may use the ``web_search`` tool. Every search is billed by the provider on top of the tokens.
    web_search_max_uses: int = Field(default=3, ge=1, le=10)
    web_search_timeout_seconds: float = Field(default=60.0, gt=0, le=300)
    web_search_max_per_run: int = Field(default=3, ge=1, le=10)
    # False: web search is off for everyone, whatever the models are set to. A supervisor can also switch it off and on at run time
    # (``PUT /platform/switches/web-search``) without a restart; either one off means off.
    web_search_enabled: bool = True
    # The only sites a search may use, as bare domains (``reuters.com``; subdomains are covered). Empty: any site. Names separated by commas
    # or spaces, or JSON. Passed to the provider, which applies it: a provider that will not take it fails the search.
    web_search_allowed_domains: Annotated[list[str], NoDecode] = Field(default_factory=list)

    @field_validator("web_search_allowed_domains", mode="before")
    @classmethod
    def _allowed_domains(cls, value: Any) -> Any:
        return parse_str_list(value)

    @field_validator("web_search_allowed_domains")
    @classmethod
    def _bare_domains(cls, domains: list[str]) -> list[str]:
        cleaned = [domain.strip().lower() for domain in domains]
        for domain in cleaned:
            if not domain or "://" in domain or " " in domain or "." not in domain:
                raise ValueError(f"{domain!r} is not a bare domain such as reuters.com")
        return cleaned

    # Originals of uploaded documents, in an S3-compatible store (SeaweedFS in docker-compose.storage.yml).
    # Off by default: versions, hashes and history work without it; only the original files are not kept.
    document_storage_enabled: bool = False
    document_storage_endpoint: str = "http://seaweedfs:8333"
    document_storage_bucket: str = "documents"
    document_storage_region: str = "us-east-1"
    document_storage_access_key: str = ""
    document_storage_secret_key: SecretStr | None = None
    document_storage_timeout_seconds: float = Field(default=10.0, gt=0)

    # Async jobs (docs/async_jobs.md). Off by default: with JOBS_ENABLED=false every route behaves as before.
    jobs_enabled: bool = False
    # Uploads up to this size go to the fast lane (interactive); larger ones to the bulk lane.
    jobs_fast_lane_max_bytes: int = Field(default=1_048_576, ge=1)
    # A soft cap on one organization's unfinished jobs, and a hard cap on the uploads waiting in the database.
    jobs_max_active_per_tenant: int = Field(default=20, ge=1)
    jobs_max_pending_blob_bytes: int = Field(default=512 * 1024 * 1024, ge=1)
    # A worker renews its lease every JOBS_HEARTBEAT_SECONDS; a job whose lease is not renewed for
    # JOBS_LEASE_SECONDS is considered abandoned and retried (crash detection takes about lease + scan interval).
    jobs_lease_seconds: float = Field(default=60.0, ge=5.0)
    jobs_heartbeat_seconds: float = Field(default=10.0, ge=1.0)
    jobs_max_attempts: int = Field(default=4, ge=1, le=20)
    jobs_retry_base_seconds: float = Field(default=5.0, ge=0.0)
    jobs_retry_cap_seconds: float = Field(default=300.0, ge=1.0)
    # A job that meets a busy model (the provider's 429, or the per-minute figures in LLM_GATEWAY_ENDPOINTS) waits the time
    # it was told and tries again without spending one of its JOBS_MAX_ATTEMPTS, this many times; after that a busy model
    # counts as any other failure. 0 turns it off (a busy model then costs an attempt, as every other error does).
    jobs_busy_retries: int = Field(default=30, ge=0)
    # A job still waiting for a worker after this long has probably lost its message: send it again.
    jobs_stale_queued_seconds: float = Field(default=300.0, ge=10.0)
    jobs_failed_blob_retention_days: float = Field(default=7.0, ge=0.0)
    jobs_outbox_retention_days: float = Field(default=3.0, ge=0.0)
    # Register the throwaway handlers used by the tests (never in production).
    jobs_enable_test_handlers: bool = False

    # Watch folders (docs/folder_watch.md): objects put under FOLDER_WATCH_PREFIX<tenant_id>/<workspace id>/watch/<file name>
    # in the document bucket are indexed into that workspace's watch collection, once each. Needs DOCUMENT_STORAGE_ENABLED.
    folder_watch_prefix: str = "workspaces/"
    folder_watch_poll_seconds: float = Field(default=5.0, ge=0.5)
    # An object is read only after its size and modification time stopped changing for this long.
    folder_watch_settle_seconds: float = Field(default=10.0, ge=0.0)

    # RabbitMQ. Each container uses the credentials of its own role (relay, worker, admin).
    rabbitmq_host: str = "rabbitmq"
    rabbitmq_port: int = Field(default=5672, ge=1, le=65535)
    rabbitmq_vhost: str = "/ai-lab"
    rabbitmq_user: str = ""
    rabbitmq_password: SecretStr | None = None
    rabbitmq_tls: bool = False
    rabbitmq_ca_file: str | None = None
    rabbitmq_management_url: str = "http://rabbitmq:15672"

    @model_validator(mode="after")
    def _models_follow_the_gateway_list(self) -> Settings:
        """Add a model by adding one entry to ``LLM_GATEWAY_ENDPOINTS``: the endpoints the app may call, and the default model,
        are taken from that list unless ``LLM_ENDPOINTS`` / ``LLM_MODEL`` are set (a blank line is not set). Set
        ``LLM_ENDPOINTS`` to allow an endpoint that is not in the list (one made by hand in MLflow), or to allow fewer."""
        if self.llm_gateway_endpoints:
            names = [entry.name for entry in self.llm_gateway_endpoints]
            if "llm_endpoints" not in self.model_fields_set:
                self.llm_endpoints = names
            if "llm_model" not in self.model_fields_set:
                self.llm_model = names[0]
        return self

    @staticmethod
    def _validate_auth_url(url: str, *, secure_cookie: bool) -> str | None:
        from urllib.parse import urlsplit

        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username:
            raise ValueError("Authentication URLs must be absolute HTTP(S) URLs")
        if parsed.fragment or parsed.query:
            raise ValueError("Authentication URLs must not contain queries or fragments")
        if not secure_cookie and parsed.hostname not in {"localhost", "127.0.0.1"}:
            raise ValueError("Insecure authentication cookies are only allowed on localhost")
        if secure_cookie and parsed.scheme != "https":
            raise ValueError("Secure authentication cookies require HTTPS URLs")
        return parsed.hostname

    def _validate_workos_auth(self) -> None:
        from cryptography.fernet import Fernet

        if not self.workos_api_key or not self.workos_api_key.get_secret_value():
            raise ValueError("WORKOS_API_KEY is required when AUTH_ENABLED=true")
        if not self.workos_client_id or not self.workos_cookie_password:
            raise ValueError("WORKOS_CLIENT_ID and WORKOS_COOKIE_PASSWORD are required")
        try:
            Fernet(self.workos_cookie_password.get_secret_value().encode())
        except (ValueError, TypeError) as exc:
            raise ValueError("WORKOS_COOKIE_PASSWORD must be a Fernet key") from exc
        if not self.auth_return_urls:
            raise ValueError("AUTH_RETURN_URLS must contain at least one application URL")
        urls = [self.workos_redirect_uri, self.auth_api_url, *self.auth_return_urls]
        hostnames = {
            self._validate_auth_url(url, secure_cookie=self.auth_cookie_secure) for url in urls
        }
        # A host-only cookie requires the UI and API to share a public hostname.
        if len(hostnames) != 1:
            raise ValueError("Authentication and application URLs must share a hostname")

    @model_validator(mode="after")
    def validate_auth(self) -> Settings:
        if (message := problem_with(self.rag_chunk_size, self.rag_chunk_overlap)) is not None:
            raise ValueError(f"RAG_CHUNK_SIZE / RAG_CHUNK_OVERLAP: {message}")
        if self.document_storage_enabled and not (
            self.document_storage_access_key and self.document_storage_secret_key
        ):
            raise ValueError(
                "DOCUMENT_STORAGE_ENABLED=true needs DOCUMENT_STORAGE_ACCESS_KEY and DOCUMENT_STORAGE_SECRET_KEY"
            )
        if not self.auth_enabled:
            # The authorization seam only synthesizes an admin development
            # principal in the local environment; anywhere else an open API
            # would be indistinguishable from a misconfiguration, so refuse.
            if self.environment != "local":
                raise ValueError(
                    "AUTH_ENABLED=false is only allowed when ENVIRONMENT=local "
                    f"(got ENVIRONMENT={self.environment!r})"
                )
            return self
        self._validate_workos_auth()
        return self

    # Redis exact cache + pgvector semantic-cache policy.
    redis_url: str = "redis://localhost:6379/0"
    cache_ttl_seconds: int = 3600
    semantic_cache_threshold: float = 0.92

    # Where the budget and quota counters live. Blank means the same Redis as the cache (REDIS_URL). The Compose stack
    # keeps them apart (``redis-state``, which never evicts): a full cache may drop any key it holds, and a dropped
    # counter is a budget that silently starts again from zero.
    redis_state_url: str = ""
    # How long one Redis call may take, connecting included. A Redis that hangs instead of refusing would otherwise hold
    # every request for as long as the operating system allows. The limits fail open, so a slow Redis costs this much
    # per call (and then nothing for ``redis_retry_seconds``), not an outage.
    redis_timeout_seconds: float = Field(default=1.0, gt=0, le=30)
    redis_retry_seconds: float = Field(default=5.0, ge=0, le=300)

    # Per-user daily token budget guardrail.
    daily_token_budget: int = 100_000
    # What a request that is still running is assumed to cost, for the requests that arrive beside it: the budget is
    # checked before an answer exists and spent after it, so without this every request sent in the same moment would
    # see the same unspent budget and pass. 0 turns the reservation off (the check is then what it used to be).
    budget_reserve_tokens: int = Field(default=4000, ge=0)
    # How many model requests one person may have running at once, across every route that calls a model (0: no
    # limit). The gateway's concurrency cap is shared by everyone, so without this one person can hold all of it.
    user_max_concurrent_requests: int = Field(default=2, ge=0)
    # A running request is forgotten after this long even if nothing released it (a process killed mid-request), so a
    # crash can lock a person out for at most this long. Longer than the longest model route the gateway allows (200 s), because
    # those routes do not renew it. An agent stream does: a run that outlives the client keeps its place by renewing it three times
    # in this time (api/middleware.py), so a run longer than this is still counted, and a killed process still loses it in this time.
    inflight_ttl_seconds: int = Field(default=300, ge=10)
    # The longest an agent run's place is renewed in all, as a safety net: nothing bounds a run's length in time, and a place
    # whose run is gone but whose renewing was somehow never stopped (a bug) would otherwise be held for ever. At this age the
    # renewing stops and the place lapses within INFLIGHT_TTL_SECONDS like any other, counted as
    # limiter_fail_open_total{stage="lease_capped"}. Keep it above the longest legitimate run: a single model call can take
    # (LLM_MAX_RETRIES + 1) times LLM_TIMEOUT_SECONDS (6 minutes by default), and a run is several calls. 0: no cap.
    inflight_max_seconds: int = Field(default=3600, ge=0)
    # Agent runs streamed at once in this process (each holds one worker thread for the whole run). A run that would be
    # one more is refused at once, so a burst of streams cannot use up the threads every other route needs.
    agent_stream_max_concurrency: int = Field(default=8, ge=1)
    # The time one interactive agent run (/chat/agent and /chat/agent/stream) has in all, however many model calls and tools it
    # makes (0: no limit). Every other timeout is for one attempt (LLM_TIMEOUT_SECONDS, a tool's own), so without this a model that
    # answers each call just inside its timeout can keep a run, its worker thread, a stream slot and the person's and
    # organization's places for minutes. When it is reached no new step starts, a model call or tool that is running is not waited
    # for beyond the time left, and the person is told the run took too long (core/deadline.py). The tokens the run already spent
    # are still counted. Background jobs are not affected: they have their own deadline. Not a cancellation: a model call already
    # sent is not taken back (the provider may still bill it). Keep it above the slowest honest run (a thinking model asked for a
    # long answer, a web search of up to WEB_SEARCH_TIMEOUT_SECONDS) and below INFLIGHT_MAX_SECONDS.
    agent_run_deadline_seconds: float = Field(default=300.0, ge=0, le=3600)
    # How long an agent run goes on with what it was told the person may do, before it asks again (docs/execution_manifest.md).
    # A run is checked at every step and before every tool call against this answer; when it is older than this the answer is
    # asked of the catalog and WorkOS again. It is therefore the longest a revocation (a workspace role removed, a tool
    # permission taken away) can go unnoticed by a run that is already going: a run started after it is refused at once. 0 asks
    # at every check (the most exact, and one WorkOS question per workspace agent each time). When the answer cannot be
    # obtained the run is stopped, not continued on the old one.
    agent_policy_ttl_seconds: float = Field(default=15.0, ge=0, le=3600)
    # The tokens one agent run may spend in all (supervisor choice, every agent step, hand-offs). It is checked *before* each model
    # call (core/token_allowance.py): a call whose estimated cost (the prompt, plus the agent's max_tokens) is more than the run has
    # left is not sent, so the run stops where it is instead of finding out afterwards. It is frozen into the run's manifest when
    # the run starts. 0 would refuse every call, so the lowest value is 1; raise it for agents that read long documents.
    agent_run_token_budget: int = Field(default=6000, ge=1)
    # How many tokens an answer is assumed to cost when the agent sets no max_tokens (the model may write more: only max_tokens is
    # a bound). It is part of the estimate above, so a higher figure stops a run sooner.
    agent_output_estimate_tokens: int = Field(default=1024, ge=0)
    # Whether promoting an agent version needs a good evaluation first (docs/agent_evaluation.md). "warn": the evaluation's warnings are
    # shown and the administrator decides, as always; the promotion is recorded on the version with what the gate would have said.
    # "require_eval": a version that has no evaluation, one that is out of date, or one below the floor below is refused with the
    # reasons, unless the administrator gives a reason to override, which is recorded. Rolling back to an older version is never
    # gated. It is set by the operator on purpose: an agent's own definition could otherwise turn its own gate off.
    agent_promotion_gate: Literal["warn", "require_eval"] = "warn"
    agent_gate_min_score: float = Field(default=0.6, ge=0, le=1)  # the lowest average judge score (0 to 1)
    agent_gate_max_drop: float = Field(default=0.05, ge=0, le=1)  # the most it may be below the live version's average
    agent_gate_min_questions: int = Field(default=5, ge=1)  # the fewest questions an evaluation may have run

    # Per-organization quotas (docs/guardrails.md), on top of the per-user budget above. A tenant's people share
    # these: one heavy user cannot spend what other organizations were promised, and one organization cannot starve
    # the others. 0 means no limit. ``tenant_quotas`` overrides the defaults for named organizations, for example
    #   TENANT_QUOTAS={"org_01ABC":{"daily_tokens":2000000,"requests_per_minute":120}}
    tenant_daily_token_quota: int = Field(default=0, ge=0)
    tenant_requests_per_minute: int = Field(default=0, ge=0)
    # How many model requests one organization's people may have running at once, across every route that calls a model and
    # every API replica together (0: no limit). USER_MAX_CONCURRENT_REQUESTS bounds one person; without this an organization
    # with several people can still hold every agent-stream slot (AGENT_STREAM_MAX_CONCURRENCY, per process) and the gateway's
    # shared concurrency cap while the other organizations are refused. It bounds how much of the shared capacity one
    # organization can hold; it does not promise any organization a share. ``tenant_quotas`` overrides it per organization
    # (``max_concurrent``).
    tenant_max_concurrent_requests: int = Field(default=0, ge=0)
    tenant_quotas: dict[str, TenantQuota] = Field(default_factory=dict)

    # The platform control plane (docs/platform_operator.md). ``platform_org_id`` is a WorkOS organization that holds no
    # customer data: signing in under it gives a session with no tenant, so every tenant action is refused and only
    # /platform routes work. ``platform_supervisors`` lists the WorkOS users (by user id, never by email) who hold the
    # platform "supervisor" role: they see every organization's usage and set its limits, and can do nothing inside one.
    # Empty org id = no platform at all.
    #   PLATFORM_SUPERVISORS='["user_01ABC"]'   or, for one or a few people, just   PLATFORM_SUPERVISORS=user_01ABC,user_01DEF
    platform_org_id: str = ""
    platform_supervisors: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # Dedicated bearer secret authenticating GitHub Actions POST /platform/drift/ci-gate uploads.
    # Unset / blank fails closed (503) so CI ingest is disabled until configured.
    ci_gate_ingest_token: SecretStr | None = None

    @field_validator("platform_supervisors", mode="before")
    @classmethod
    def _supervisor_ids(cls, value: Any) -> Any:
        """Accept a JSON list or a plain list of ids separated by commas or spaces: a bare id is a natural way to write one."""
        return parse_str_list(value)

    # Live guardrails on /chat, /chat/agent and /rag/query (docs/guardrails.md). ``enforce`` blocks what it
    # recognises as an attack or unsafe request and redacts PII from answers; ``monitor`` only counts and logs what
    # it would have done (to tune it against real traffic before turning it on); ``off`` disables it.
    guardrails_mode: Literal["enforce", "monitor", "off"] = "enforce"
    # What to do with PII and secrets (e-mail, phone, card, SSN, API keys) found in a model's answer.
    guardrails_output_pii: Literal["redact", "allow"] = "redact"
    # The same for what a person *sends*: PII and secrets in a question (and in the earlier turns) are replaced by ``[REDACTED_*]``
    # before any model sees them, and before a question is used as a cache key. What is saved to the person's own conversation is
    # as they wrote it (``chat_history_redact_stored``). ``monitor`` counts without changing the text; ``off`` mode skips it.
    guardrails_input_pii: Literal["redact", "allow"] = "redact"
    # What a person who writes about harming themselves is shown, instead of the plain refusal. Blank: the built-in message (it points to
    # emergency services and to findahelpline.com). Put your own organization's resources here (an employee assistance line).
    guardrails_crisis_message: str = ""
    # Subjects refused outright, even for a question that only asks about them ("what is a terrorist?"), on top of the requests to do
    # harm that are always refused. A list of names (terrorism, explosives, profanity: a request for vulgar language) separated by commas, or JSON; ``none`` allows every
    # subject. It follows ``guardrails_mode`` (monitor counts, off allows). A keyword list: it also refuses a news question, a course
    # or a security team's own work on the subject (docs/guardrails.md).
    guardrails_blocked_topics: Annotated[
        list[BlockedTopic], NoDecode
    ] = Field(default_factory=_default_blocked_topics)

    @field_validator("guardrails_blocked_topics", mode="before")
    @classmethod
    def _blocked_topics(cls, value: Any) -> Any:
        """Accept a JSON list, or names separated by commas or spaces; ``none`` is an empty list (a blank line is the default)."""
        return parse_str_list(value, lowercase=True, none_means_empty=True)

    # Name of this API replica (set per replica in compose). Returned as
    # X-Served-By so load balancing and failover can be observed from outside.
    api_instance_name: str | None = None

    # Create the shared Postgres tables once at API start (under an advisory
    # lock) so concurrent first requests on several replicas never race DDL.
    schema_warmup_on_startup: bool = True

    # Authorization audit trail: denials are always logged; set true to also
    # log every allow decision.
    authz_log_allows: bool = False

    # Better Stack log shipping — optional; request logging stays local
    # (stdout only) until both of these are set.
    betterstack_source_token: SecretStr | None = None
    betterstack_ingesting_host: str | None = None

    # Sentry (or self-hosted GlitchTip) error tracking — optional; disabled until
    # SENTRY_DSN is set. Traces stay off unless explicitly sampled above 0.
    sentry_dsn: SecretStr | None = None
    sentry_environment: str = ""
    sentry_release: str = ""
    sentry_traces_sample_rate: float = Field(default=0.0, ge=0.0, le=1.0)

    # Browser traffic uses the frontend's same-origin API rewrite; direct
    # cross-origin credentialed requests are not enabled.
    cors_allow_origins: list[str] = ["*"]

    # Host-process defaults. Compose overrides the host and internal port.
    postgres_host: str = "localhost"
    postgres_port: int = Field(default=5433, ge=1, le=65535)
    postgres_db: str = "mlflow_langgraph"
    postgres_user: str = "ai_engineer"
    postgres_password: SecretStr | None = None

    @property
    def api_url(self) -> str:
        return (self.internal_api_url or self.auth_api_url).rstrip("/")

    def _tenant_quota_override(self, tenant_id: str | None) -> TenantQuota | None:
        return self.tenant_quotas.get(tenant_id) if tenant_id else None

    def quota_for(self, tenant_id: str | None) -> tuple[int, int]:
        """``(daily_tokens, requests_per_minute)`` for an organization; 0 is unlimited."""
        override = self._tenant_quota_override(tenant_id)
        tokens = self.tenant_daily_token_quota
        rate = self.tenant_requests_per_minute
        if override is not None:
            tokens = tokens if override.daily_tokens is None else override.daily_tokens
            rate = rate if override.requests_per_minute is None else override.requests_per_minute
        return tokens, rate

    def max_concurrent_for(self, tenant_id: str | None) -> int:
        """How many requests an organization's people may have running at once; 0 is unlimited."""
        override = self._tenant_quota_override(tenant_id)
        if override is not None and override.max_concurrent is not None:
            return override.max_concurrent
        return self.tenant_max_concurrent_requests

    @property
    def postgres_tracking_uri(self) -> str:
        """SQLAlchemy-style URI for MLflow's Postgres backend.

        quote_plus() is required, not optional — the password can contain
        characters like '@' and '#' that are otherwise ambiguous in a URI
        (verified: an unescaped '#' truncates the URI at the fragment marker,
        and an unescaped '@' inside the password confuses the userinfo/host
        split).
        """
        password = (
            quote_plus(self.postgres_password.get_secret_value(), safe="")
            if self.postgres_password
            else ""
        )
        return (
            f"postgresql://{quote_plus(self.postgres_user)}:{password}"
            f"@{self.postgres_host}:{self.postgres_port}/{quote_plus(self.postgres_db)}"
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


_T = TypeVar("_T")


def current_git_sha() -> str:
    """The build's Git revision from ``GIT_SHA``, or ``'unknown'`` outside a built image."""
    return os.environ.get("GIT_SHA", "unknown")


def cached_for_settings(
    slot: tuple[object, _T] | None,
    settings: Settings,
    factory: Callable[[Settings], _T],
) -> tuple[object, _T]:
    """Rebuild ``factory(settings)`` only when the ``Settings`` object identity changes (Settings is not hashable)."""
    if slot is None or slot[0] is not settings:
        return (settings, factory(settings))
    return slot
