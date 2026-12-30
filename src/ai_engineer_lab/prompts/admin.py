"""Creating, versioning, promoting and deleting prompt templates in an organization's own MLflow registry workspace.

A template is a registry prompt tagged ``kind=template``: Jinja text with ``{{ variables }}`` that the prompt lab fills in.
An organization writes only to its own workspace; the platform's templates are changed by the seed script, never here.
Creating a template with the name of a platform one replaces it for that organization alone.

Lifecycle, as for agents: the first version of a new template goes live at once; every later version waits on the
``staging`` alias and is used by nobody until it is promoted. Promoting any version, an older one included, moves
``production``. The text is checked in the template sandbox before it is saved, so what is stored can be rendered.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol

from jinja2 import TemplateError, TemplateSyntaxError
from mlflow.exceptions import MlflowException
from mlflow.utils.workspace_context import get_request_workspace
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.prompts.mlflow_backend import (
    PRODUCTION_ALIAS,
    STAGING_ALIAS,
    PromptStore,
    StoredPrompt,
    collect_workspace_names,
    workspace_scopes,
)
from ai_engineer_lab.prompts.registry_writer import RegistryWriter
from ai_engineer_lab.prompts.template import PromptTemplate, check_template
from ai_engineer_lab.tracking.workspaces import tenant_workspace_name

logger = logging.getLogger(__name__)

KIND = "template"
NAME_PATTERN = r"^[a-z][a-z0-9_-]{1,62}$"
RESERVED_NAMES = frozenset({"options"})  # GET /prompts/options
RESERVED_PREFIX = "agent_"  # the platform's own agent stage prompts: a template must not shadow one by accident
MAX_TEMPLATE_CHARS = 20000
MAX_DESCRIPTION_CHARS = 200
MAX_TEMPLATES_PER_ORGANIZATION = 100
MAX_VERSIONS_SHOWN = 50
MAX_VARIABLES = 20
MAX_VARIABLE_CHARS = 8000


class PromptAdminError(Exception):
    """A request the admin API refuses; ``status`` is the HTTP status to answer with."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class PromptDraft(BaseModel):
    """What an administrator writes for a new template or a new version of one."""

    model_config = ConfigDict(extra="forbid")

    template: str = Field(max_length=MAX_TEMPLATE_CHARS)
    description: str = Field(default="", max_length=MAX_DESCRIPTION_CHARS)

    @field_validator("template", "description")
    @classmethod
    def _trimmed(cls, value: str) -> str:
        return value.strip()

    @field_validator("template")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value:
            raise ValueError("write the template text")
        return value


class CreatePromptRequest(PromptDraft):
    name: str = Field(pattern=NAME_PATTERN)


class PromptPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    variables: dict[str, str] = Field(default_factory=dict)
    # A version number to render; the live one when left out.
    version: int | None = Field(default=None, ge=1)

    @field_validator("variables")
    @classmethod
    def _bounded(cls, variables: dict[str, str]) -> dict[str, str]:
        if len(variables) > MAX_VARIABLES:
            raise ValueError(f"at most {MAX_VARIABLES} variables")
        for name, value in variables.items():
            if len(value) > MAX_VARIABLE_CHARS:
                raise ValueError(f"variable {name!r} is longer than {MAX_VARIABLE_CHARS} characters")
        return variables


class PromptPreview(BaseModel):
    rendered_prompt: str
    variables: list[str]
    # Variables the template uses that were left empty: they render as nothing.
    missing: list[str]


class PromptLimits(BaseModel):
    template_chars: int
    description_chars: int
    templates_per_organization: int


class PromptOptions(BaseModel):
    limits: PromptLimits


class PromptSummary(BaseModel):
    name: str
    description: str
    version: int
    label: str
    variables: list[str]
    # "organization" for a template this organization wrote, "platform" for one every organization shares.
    source: str
    # When the live version was created (UTC); None when the registry did not say.
    updated_at: datetime | None = None


class PromptVersion(BaseModel):
    version: int
    label: str
    production: bool
    staging: bool
    description: str
    template: str
    variables: list[str]


class PromptDetail(PromptSummary):
    template: str
    editable: bool
    versions: list[PromptVersion]
    # Tenant/platform promotion gate status for this template.
    gate_enabled: bool = False
    gate_dataset: str | None = None
    # True when a tenant override of a gated platform prompt is waiting on staging before replacing production.
    override_pending: bool = False


class PromptDeleted(BaseModel):
    name: str
    versions_deleted: int
    # True when the organization had replaced a platform template of this name: the platform's is used again.
    platform_template_now_used: bool


class PromptWriter(Protocol):
    """The registry operations an organization's workspace needs; ``tenant_id`` None is the workspace in use."""

    def prompt_kind(self, tenant_id: str | None, name: str) -> str | None: ...

    def template_names(self, tenant_id: str | None) -> list[str]: ...

    def version_numbers(self, tenant_id: str | None, name: str) -> list[int]: ...

    def register(self, tenant_id: str | None, name: str, template: str, description: str) -> int: ...

    def set_alias(self, tenant_id: str | None, name: str, alias: str, version: int) -> None: ...

    def delete_template(self, tenant_id: str | None, name: str) -> int:
        """Remove every version and alias of template ``name`` from the workspace; how many versions there were."""
        ...


class MlflowPromptWriter(RegistryWriter):
    """A template is a registry prompt tagged ``kind=template`` whose text is the Jinja template."""

    def template_names(self, tenant_id: str | None) -> list[str]:
        return self.names_of_kind(tenant_id, KIND)

    def register(self, tenant_id: str | None, name: str, template: str, description: str) -> int:
        tags = {"kind": KIND, **({"template.description": description} if description else {})}
        return self.register_version(tenant_id, name, template, tags, "template version")

    def delete_template(self, tenant_id: str | None, name: str) -> int:
        return self.delete_prompt(tenant_id, name)


def _variables(name: str, stored: StoredPrompt) -> list[str]:
    return PromptTemplate(name, stored.label, stored.description, stored.template).variables


class PromptAdmin:
    def __init__(
        self,
        settings: Settings,
        store: PromptStore,
        writer: PromptWriter,
        invalidate: Callable[[str | None], None],
        *,
        policy_lookup: Callable[[str | None, str], object | None] | None = None,
    ) -> None:
        self._settings = settings
        self._store = store
        self._writer = writer
        self._invalidate = invalidate
        self._policy_lookup = policy_lookup

    def _lookup_policy(
        self, tenant_id: str, name: str, *, strict: bool
    ) -> object | None:
        assert self._policy_lookup is not None
        try:
            return self._policy_lookup(tenant_id, name)
        except Exception as exc:
            if strict:
                raise PromptAdminError(
                    503, "Evaluation policies are temporarily unavailable. Try again later."
                ) from exc
            logger.warning(
                "evaluation policy lookup failed for %s/%s; using fallback config",
                tenant_id,
                name,
                exc_info=True,
            )
            return None

    def _gate_config(
        self, tenant_id: str | None, name: str, *, strict: bool = False
    ) -> tuple[bool, str | None, str | None, str | None]:
        """Return ``(gate_enabled, dataset_name, expected_dataset_id, model)`` for ``(tenant_id, name)``.

        When ``strict`` is True (``create`` / ``promote``), a policy lookup outage fails closed with 503
        rather than silently skipping a tenant's gate.
        """
        if tenant_id is not None and self._policy_lookup is not None:
            policy = self._lookup_policy(tenant_id, name, strict=strict)
            if policy is not None:
                enabled = bool(getattr(policy, "gate_enabled", True))
                dataset_name = getattr(policy, "dataset_name", None) if enabled else None
                dataset_id = getattr(policy, "dataset_id", None) if enabled else None
                model = getattr(policy, "model", None)
                return (enabled and bool(dataset_name)), dataset_name, dataset_id, model
        fallback_dataset = self._settings.prompt_promotion_datasets.get(name)
        return (fallback_dataset is not None), fallback_dataset, None, None

    def _has_platform_template(
        self, tenant_id: str | None, name: str, *, strict: bool = False
    ) -> bool:
        if tenant_id is None:
            return False
        platform_ws = self._settings.prompt_platform_workspace
        try:
            stored = self._store.load(name, None, platform_ws)
        except MlflowException as exc:
            if strict:
                raise PromptAdminError(
                    503, "Platform prompt templates are temporarily unavailable. Try again later."
                ) from exc
            return False
        return stored is not None and stored.tags.get("kind") == KIND

    def options(self) -> PromptOptions:
        return PromptOptions(
            limits=PromptLimits(
                template_chars=MAX_TEMPLATE_CHARS,
                description_chars=MAX_DESCRIPTION_CHARS,
                templates_per_organization=MAX_TEMPLATES_PER_ORGANIZATION,
            )
        )

    # ── reading
    def _live(self, tenant_id: str | None, name: str) -> tuple[str | None, StoredPrompt] | None:
        """Where the template is served from (the organization's own workspace first) and its production version."""
        for workspace, skippable in workspace_scopes(self._settings, tenant_id):
            try:
                stored = self._store.load(name, None, workspace)
            except MlflowException:
                if skippable:
                    continue
                raise
            if stored is not None and stored.tags.get("kind") == KIND:
                return workspace, stored
        return None

    def _source(self, tenant_id: str | None, workspace: str | None) -> str:
        own = tenant_workspace_name(tenant_id) if tenant_id else None
        return "organization" if own is not None and workspace == own else "platform"

    def _summary(self, tenant_id: str | None, name: str, workspace: str | None, stored: StoredPrompt) -> PromptSummary:
        return PromptSummary(
            name=name,
            description=stored.description,
            version=stored.number,
            label=stored.label,
            variables=_variables(name, stored),
            source=self._source(tenant_id, workspace),
            updated_at=(
                datetime.fromtimestamp(stored.created_at / 1000, tz=UTC)
                if stored.created_at is not None
                else None
            ),
        )

    def list(self, tenant_id: str | None) -> list[PromptSummary]:
        names = collect_workspace_names(self._settings, self._store, tenant_id, kind=KIND)
        found: list[PromptSummary] = []
        for name in names:
            live = self._live(tenant_id, name)
            if live is not None:
                found.append(self._summary(tenant_id, name, live[0], live[1]))
        return found

    def _pending_override(
        self, tenant_id: str | None, name: str
    ) -> tuple[str, StoredPrompt] | None:
        if tenant_id is None or self._writer.prompt_kind(tenant_id, name) != KIND:
            return None
        ws = tenant_workspace_name(tenant_id)
        if self._store.load(name, None, ws) is not None:
            return None
        staging_num = self._store.alias_version(name, STAGING_ALIAS, ws)
        numbers = sorted(self._store.versions(name, ws).values())[-MAX_VERSIONS_SHOWN:]
        if not numbers:
            return None
        target = staging_num if staging_num in numbers else numbers[-1]
        stored = self._store.load(name, target, ws)
        return (ws, stored) if stored is not None else None

    def detail(self, tenant_id: str | None, name: str) -> PromptDetail:
        # If the tenant created a gated override whose v1 is waiting on staging (no tenant production alias yet),
        # show the tenant's staged override cleanly while the platform production prompt keeps serving traffic.
        pending = self._pending_override(tenant_id, name)
        if pending is not None:
            return self._detail(tenant_id, name, *pending, override_pending=True)
        live = self._live(tenant_id, name)
        if live is None:
            raise PromptAdminError(404, "Unknown template.")
        return self._detail(tenant_id, name, *live)

    def _detail(
        self,
        tenant_id: str | None,
        name: str,
        workspace: str | None,
        stored: StoredPrompt,
        *,
        override_pending: bool = False,
    ) -> PromptDetail:
        summary = self._summary(tenant_id, name, workspace, stored)
        staging = self._store.alias_version(name, STAGING_ALIAS, workspace)
        numbers = sorted(self._store.versions(name, workspace).values())[-MAX_VERSIONS_SHOWN:]
        versions: list[PromptVersion] = []
        for number in numbers:
            item = self._store.load(name, number, workspace)
            if item is not None:
                versions.append(
                    PromptVersion(
                        version=number,
                        label=item.label,
                        production=(not override_pending and number == stored.number),
                        staging=number == staging,
                        description=item.description,
                        template=item.template,
                        variables=_variables(name, item),
                    )
                )
        gate_enabled, gate_dataset, _, _ = self._gate_config(tenant_id, name)
        return PromptDetail(
            **summary.model_dump(),
            template=stored.template,
            editable=summary.source == "organization" or tenant_id is None,
            versions=versions,
            gate_enabled=gate_enabled,
            gate_dataset=gate_dataset,
            override_pending=override_pending,
        )

    def preview(self, tenant_id: str | None, name: str, request: PromptPreviewRequest) -> PromptPreview:
        """Fill a template in, without asking a model: to see what it will say."""
        live = self._pending_override(tenant_id, name) or self._live(tenant_id, name)
        if live is None:
            raise PromptAdminError(404, "Unknown template.")
        workspace, stored = live
        if request.version is not None and request.version != stored.number:
            loaded = self._store.load(name, request.version, workspace)
            if loaded is None:
                raise PromptAdminError(404, f"Template '{name}' has no version {request.version}.")
            stored = loaded
        template = PromptTemplate(name, stored.label, stored.description, stored.template)
        try:
            rendered = template.render(request.variables)
        except Exception as exc:
            raise PromptAdminError(422, f"The template cannot be rendered with these values: {exc}") from None
        missing = [variable for variable in template.variables if not request.variables.get(variable, "").strip()]
        return PromptPreview(rendered_prompt=rendered, variables=template.variables, missing=missing)

    # ── writing
    @staticmethod
    def _checked(template: str) -> None:
        try:
            check_template(template)
        except TemplateSyntaxError as exc:
            raise PromptAdminError(422, f"Template syntax error on line {exc.lineno}: {exc.message}") from None
        except TemplateError as exc:
            raise PromptAdminError(422, f"The template cannot be rendered: {exc}") from None

    def _changed(self, tenant_id: str | None, name: str) -> PromptDetail:
        self._invalidate(tenant_id)
        return self.detail(tenant_id, name)

    def create(self, tenant_id: str | None, name: str, draft: PromptDraft) -> PromptDetail:
        if name in RESERVED_NAMES or name.startswith(RESERVED_PREFIX):
            raise PromptAdminError(422, f"'{name}' is reserved; the platform uses names like it.")
        self._checked(draft.template)
        if self._writer.prompt_kind(tenant_id, name) is not None:
            raise PromptAdminError(409, f"'{name}' already exists in this organization; add a version to it.")
        if len(self._writer.template_names(tenant_id)) >= MAX_TEMPLATES_PER_ORGANIZATION:
            raise PromptAdminError(409, f"An organization can define at most {MAX_TEMPLATES_PER_ORGANIZATION} templates.")
        gate_enabled, _, _, _ = self._gate_config(tenant_id, name, strict=True)
        stage_override = gate_enabled and self._has_platform_template(tenant_id, name, strict=True)
        number = self._writer.register(tenant_id, name, draft.template, draft.description)
        if stage_override:
            # Overriding a gated platform prompt must pass evaluation before replacing the live platform version.
            self._writer.set_alias(tenant_id, name, STAGING_ALIAS, number)
        else:
            self._writer.set_alias(tenant_id, name, PRODUCTION_ALIAS, number)
        return self._changed(tenant_id, name)

    def add_version(self, tenant_id: str | None, name: str, draft: PromptDraft) -> PromptDetail:
        kind = self._writer.prompt_kind(tenant_id, name)
        if kind is None:
            raise PromptAdminError(404, "This organization has no template of that name; create one first.")
        if kind != KIND:
            raise PromptAdminError(409, f"'{name}' is not a template.")
        self._checked(draft.template)
        number = self._writer.register(tenant_id, name, draft.template, draft.description)
        self._writer.set_alias(tenant_id, name, STAGING_ALIAS, number)
        return self._changed(tenant_id, name)

    def promote(self, tenant_id: str | None, name: str, version: int) -> PromptDetail:
        if self._writer.prompt_kind(tenant_id, name) != KIND:
            raise PromptAdminError(404, "This organization has no template of that name.")
        if version not in self._writer.version_numbers(tenant_id, name):
            raise PromptAdminError(404, f"Template '{name}' has no version {version}.")
        gate_enabled, dataset_name, expected_dataset_id, model = self._gate_config(
            tenant_id, name, strict=True
        )
        if gate_enabled and dataset_name is not None:
            from ai_engineer_lab.evaluation.prompt_drift import (
                DriftError,
                require_passing_evaluation,
            )

            workspace = tenant_workspace_name(tenant_id) if tenant_id else get_request_workspace() or "default"
            baseline_ws = self._settings.prompt_platform_workspace if tenant_id else None
            try:
                require_passing_evaluation(
                    self._settings,
                    workspace=workspace,
                    name=name,
                    version=version,
                    store=self._store,
                    dataset_name=dataset_name,
                    expected_dataset_id=expected_dataset_id,
                    model=model,
                    baseline_workspace=baseline_ws,
                )
            except DriftError as exc:
                raise PromptAdminError(409, str(exc)) from None
            except Exception:
                raise PromptAdminError(503, "The prompt evaluation could not be verified. Try again later.") from None
        self._writer.set_alias(tenant_id, name, PRODUCTION_ALIAS, version)
        return self._changed(tenant_id, name)

    def delete(self, tenant_id: str | None, name: str) -> PromptDeleted:
        """Erase one of the organization's own templates, every version. It cannot be brought back."""
        if self._writer.prompt_kind(tenant_id, name) != KIND:
            raise PromptAdminError(404, "This organization has no template of that name.")
        deleted = self._writer.delete_template(tenant_id, name)
        self._invalidate(tenant_id)
        return PromptDeleted(
            name=name,
            versions_deleted=deleted,
            platform_template_now_used=self._live(tenant_id, name) is not None,
        )
