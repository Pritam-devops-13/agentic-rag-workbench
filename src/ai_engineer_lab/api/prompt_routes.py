"""Prompt templates in the MLflow registry: list what the caller can use, and (administrators) write, version, promote,
preview and delete the organization's own. Running one is ``POST /prompt-lab/run``.

Everything here acts on the caller's own organization; platform templates are read-only.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, Field

from ai_engineer_lab.api.authz_deps import require
from ai_engineer_lab.api.dependencies import settings_dependency
from ai_engineer_lab.api.validators import confirm_matching_name
from ai_engineer_lab.authz import Action, AuthenticatedUser
from ai_engineer_lab.core.config import Settings, cached_for_settings
from ai_engineer_lab.persistence.eval_policy_store import postgres_eval_policy_store
from ai_engineer_lab.prompts import registry
from ai_engineer_lab.prompts.admin import (
    NAME_PATTERN,
    CreatePromptRequest,
    MlflowPromptWriter,
    PromptAdmin,
    PromptAdminError,
    PromptDeleted,
    PromptDetail,
    PromptDraft,
    PromptOptions,
    PromptPreview,
    PromptPreviewRequest,
    PromptSummary,
)
from ai_engineer_lab.prompts.mlflow_backend import MlflowPromptStore

router = APIRouter(prefix="/prompts", tags=["prompts"])

TemplateName = Annotated[str, Path(pattern=NAME_PATTERN)]


class PromoteRequest(BaseModel):
    version: int = Field(ge=1)


_shared: tuple[object, PromptAdmin] | None = None


def _admin(settings: Settings) -> PromptAdmin:
    """The process's admin object, rebuilt only if the settings object changes (Settings is not hashable)."""
    global _shared

    def build(s: Settings) -> PromptAdmin:
        def lookup_policy(tenant_id: str | None, name: str) -> object | None:
            if not tenant_id:
                return None
            with postgres_eval_policy_store(tenant_id, s) as store:
                return store.get(name)

        return PromptAdmin(
            s,
            MlflowPromptStore(s.mlflow_tracking_uri),
            MlflowPromptWriter(s),
            registry.invalidate,
            policy_lookup=lookup_policy,
        )

    _shared = cached_for_settings(_shared, settings, build)
    return _shared[1]


def prompt_admin_dependency(
    settings: Annotated[Settings, Depends(settings_dependency)],
) -> PromptAdmin:
    return _admin(settings)


Admin = Annotated[PromptAdmin, Depends(prompt_admin_dependency)]
Reader = Annotated[AuthenticatedUser, Depends(require(Action.PROMPT_READ))]
Manager = Annotated[AuthenticatedUser, Depends(require(Action.PROMPT_MANAGE))]


def _refuse(exc: PromptAdminError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=exc.message)


# Declared before "/{name}", which would otherwise take "options" for a template name.
@router.get("/options", response_model=PromptOptions)
def prompt_options(admin: Admin, _user: Reader) -> PromptOptions:
    return admin.options()


@router.get("", response_model=list[PromptSummary])
def list_prompts(admin: Admin, user: Reader) -> list[PromptSummary]:
    return admin.list(user.tenant_id)


@router.get("/{name}", response_model=PromptDetail)
def get_prompt(name: TemplateName, admin: Admin, user: Reader) -> PromptDetail:
    try:
        return admin.detail(user.tenant_id, name)
    except PromptAdminError as exc:
        raise _refuse(exc) from None


@router.post("", response_model=PromptDetail, status_code=201)
def create_prompt(body: CreatePromptRequest, admin: Admin, user: Manager) -> PromptDetail:
    draft = PromptDraft(template=body.template, description=body.description)
    try:
        return admin.create(user.tenant_id, body.name, draft)
    except PromptAdminError as exc:
        raise _refuse(exc) from None


@router.post("/{name}/versions", response_model=PromptDetail, status_code=201)
def add_prompt_version(
    name: TemplateName, body: PromptDraft, admin: Admin, user: Manager
) -> PromptDetail:
    try:
        return admin.add_version(user.tenant_id, name, body)
    except PromptAdminError as exc:
        raise _refuse(exc) from None


@router.post("/{name}/promote", response_model=PromptDetail)
def promote_prompt(
    name: TemplateName, body: PromoteRequest, admin: Admin, user: Manager
) -> PromptDetail:
    try:
        return admin.promote(user.tenant_id, name, body.version)
    except PromptAdminError as exc:
        raise _refuse(exc) from None


@router.post("/{name}/preview", response_model=PromptPreview)
def preview_prompt(
    name: TemplateName, body: PromptPreviewRequest, admin: Admin, user: Manager
) -> PromptPreview:
    try:
        return admin.preview(user.tenant_id, name, body)
    except PromptAdminError as exc:
        raise _refuse(exc) from None


@router.delete("/{name}", response_model=PromptDeleted)
def delete_prompt(
    name: TemplateName, admin: Admin, user: Manager, confirm: Annotated[str, Query()] = ""
) -> PromptDeleted:
    # Erasing every version of a template cannot be undone, so the caller has to name it a second time.
    confirm_matching_name(name, confirm, "template")
    try:
        return admin.delete(user.tenant_id, name)
    except PromptAdminError as exc:
        raise _refuse(exc) from None
