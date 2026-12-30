"""The log entry an administrator's deletion of someone else's chat must leave before the chat is removed."""

from __future__ import annotations

import logging

from fastapi import HTTPException

from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.persistence.chat_review import ChatReview

logger = logging.getLogger(__name__)


def record_admin_deletion(
    review: ChatReview,
    user: AuthenticatedUser,
    conversation_id: str,
    member_id: str,
    *,
    turns: int,
) -> None:
    """Log first; if the log cannot be written nothing is deleted (503), like opening a chat."""
    try:
        review.record(
            reviewer_id=user.user_id,
            reviewer_email=user.email,
            project_id=None,
            conversation_id=conversation_id,
            member_id=member_id,
            turns_shown=turns,
            action="deleted",
        )
    except Exception as exc:
        logger.warning("chat review log write failed: %s", type(exc).__name__)
        raise HTTPException(
            503,
            "Chats cannot be deleted right now. Try again shortly.",
            headers={"Retry-After": "5"},
        ) from exc
    logger.info(
        "chat_deleted_by_admin",
        extra={
            "fields": {
                "event": "chat_deleted_by_admin",
                "tenant_id": user.tenant_id,
                "actor_id": user.user_id,
                "conversation_id": conversation_id,
                "member_id": member_id,
                "turns": turns,
            }
        },
    )
