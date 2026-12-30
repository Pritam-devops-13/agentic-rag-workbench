"""Which function runs which job type."""

from __future__ import annotations

import logging
from collections.abc import Callable

from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.jobs.context import Handler

logger = logging.getLogger(__name__)

_HANDLERS: dict[str, Handler] = {}


def register(job_type: str) -> Callable[[Handler], Handler]:
    def decorator(handler: Handler) -> Handler:
        _HANDLERS[job_type] = handler
        return handler

    return decorator


def get_handler(job_type: str) -> Handler | None:
    return _HANDLERS.get(job_type)


def registered() -> dict[str, Handler]:
    return dict(_HANDLERS)


def load_handlers(settings: Settings) -> None:
    """Import the handler modules (which register themselves). Test handlers only when explicitly enabled."""
    import importlib

    for module in (
        "ai_engineer_lab.jobs.handlers.ingest",
        "ai_engineer_lab.jobs.handlers.judge",
        "ai_engineer_lab.jobs.handlers.agent_eval",
        "ai_engineer_lab.jobs.handlers.prompt_eval",
    ):
        try:
            importlib.import_module(module)
        except ModuleNotFoundError as exc:
            if exc.name != module:  # a missing dependency of the handler is a real error
                raise
            logger.debug("handler module %s is not installed yet", module)
    if settings.jobs_enable_test_handlers:
        importlib.import_module("ai_engineer_lab.jobs.handlers.testing")
