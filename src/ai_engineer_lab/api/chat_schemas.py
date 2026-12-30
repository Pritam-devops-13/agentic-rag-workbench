"""Shared request/response schemas for ``/chat`` and ``/chat/agent``."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from ai_engineer_lab.clients.chat_history import (
    MAX_HISTORY_CHARS,
    MAX_HISTORY_TURNS,
    MAX_TURN_CHARS,
)
from ai_engineer_lab.core.reply_style import CustomStyle

# A client-chosen id that groups the traces of one conversation (MLflow's Sessions view). It only
# labels traces inside the caller's own organization, so it needs a sane shape, not secrecy.
SessionId = Annotated[str | None, Field(default=None, pattern=r"^[A-Za-z0-9._:-]{1,64}$")]


class StyleSelectionMixin(BaseModel):
    """Shared reply-style selection fields and validator for chat and agent requests."""

    style: Literal["precise", "balanced", "creative", "custom"] | None = None
    custom: CustomStyle | None = None

    @model_validator(mode="after")
    def _custom_belongs_to_custom(self) -> StyleSelectionMixin:
        if self.custom is not None and self.style != "custom":
            raise ValueError("custom settings go with style 'custom'")
        return self


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1, max_length=MAX_TURN_CHARS)


class ChatRequest(StyleSelectionMixin):
    question: str
    # Accepted for older clients and ignored: the server chooses the experiment (a fixed name
    # inside the caller's organization workspace), so a client cannot create experiments.
    experiment_name: str | None = None
    use_cache: bool = True
    model: str | None = None
    session_id: SessionId = None
    # Earlier turns for stateless callers (oldest first). Saved conversations (``conversation_id`` /
    # ``save_history``) load history from Postgres instead and reject requests that send both.
    history: list[ChatTurn] = Field(default_factory=list, max_length=MAX_HISTORY_TURNS)
    conversation_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    save_history: bool = False
    # Answer with the web (docs/web_search.md): only for models listed in ``GET /chat/models`` ``web_search``;
    # web answers are not cached.
    web_search: bool = False

    @model_validator(mode="after")
    def _history_comes_from_one_place(self) -> ChatRequest:
        if self.conversation_id and self.history:
            raise ValueError(
                "history is loaded from the saved conversation; do not send it as well"
            )
        return self

    @field_validator("history")
    @classmethod
    def _history_fits(cls, history: list[ChatTurn]) -> list[ChatTurn]:
        if sum(len(turn.content) for turn in history) > MAX_HISTORY_CHARS:
            raise ValueError(f"the history is longer than {MAX_HISTORY_CHARS} characters")
        return history


class ChatModels(BaseModel):
    """The models a person may pick for a question. Names only: what they cost is not a member's concern."""

    default: str
    models: list[str]
    labels: dict[str, str] = {}
    web_search: list[str] = []
