"""Structured JSON request logging with optional Better Stack shipping.

Lives under ``core/`` (not under ``api/``) because it is shared across the API,
relay, workers, and watcher processes.
"""
from __future__ import annotations

import json
import logging
import logging.handlers
import queue
import urllib.request
from urllib.parse import urlsplit

from ai_engineer_lab.core.log_context import current_log_fields

LOGGER_NAME = "api.requests"

_BETTERSTACK_TIMEOUT_SECONDS = 5
_RESERVED_FIELDS = frozenset({"timestamp", "level", "message", "logger", "exception"})
_queue_listener: logging.handlers.QueueListener | None = None


def _normalize_betterstack_url(host: str) -> str:
    raw = host.strip().rstrip("/")
    if not raw:
        raise ValueError("Better Stack ingesting host must not be empty")
    if "://" in raw:
        parts = urlsplit(raw)
        if parts.scheme != "https" or not parts.netloc:
            raise ValueError("Better Stack ingesting host must use https")
        return f"https://{parts.netloc}{parts.path}".rstrip("/")
    return f"https://{raw}"


class JsonFormatter(logging.Formatter):
    """Renders one JSON object per log line."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "message": record.getMessage(),
        }
        if record.name != LOGGER_NAME:
            payload["logger"] = record.name  # request lines keep their shape; everything else says where it came from
        for source in (current_log_fields(), getattr(record, "fields", {})):
            for key, value in source.items():
                if key not in _RESERVED_FIELDS:
                    payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)[-4000:]
        return json.dumps(payload, default=str)


class BetterStackHandler(logging.Handler):
    """Ships formatted log records to a Better Stack log source over HTTPS.

    Meant to run behind a ``QueueListener`` (see ``configure_logging``) so a
    slow or unreachable Better Stack endpoint never blocks the request thread
    that produced the log line.
    """

    def __init__(self, source_token: str, ingesting_host: str) -> None:
        super().__init__()
        self._source_token = source_token
        self._url = _normalize_betterstack_url(ingesting_host)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            request = urllib.request.Request(
                self._url,
                data=self.format(record).encode("utf-8"),
                method="POST",
                headers={
                    "Authorization": f"Bearer {self._source_token}",
                    "Content-Type": "application/json",
                },
            )
            urllib.request.urlopen(request, timeout=_BETTERSTACK_TIMEOUT_SECONDS)
        except Exception:
            # Best-effort telemetry: never let shipping failures surface,
            # here or via Handler.handleError's default stderr dump.
            pass


def _build_betterstack_handler() -> BetterStackHandler | None:
    from ai_engineer_lab.core.config import get_settings

    settings = get_settings()
    if not settings.betterstack_source_token or not settings.betterstack_ingesting_host:
        return None

    handler = BetterStackHandler(
        settings.betterstack_source_token.get_secret_value(),
        settings.betterstack_ingesting_host,
    )
    handler.setFormatter(JsonFormatter())
    return handler


def configure_logging(level: int = logging.INFO) -> logging.Logger:
    """Idempotent setup of the shared request logger.

    Always logs JSON to stdout. Additionally ships to Better Stack — off the
    request thread, via a background ``QueueListener`` — when both
    ``betterstack_source_token`` and ``betterstack_ingesting_host`` are set;
    otherwise logging stays entirely local.
    """
    logger = logging.getLogger(LOGGER_NAME)
    if not logger.handlers:
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(JsonFormatter())
        logger.addHandler(stream_handler)

        logger.propagate = False

    # Reconcile optional shipping separately from stdout setup. Only build the
    # handler when no QueueHandler is attached yet so hot log_request() paths do
    # not read settings or allocate/discard handlers on every request.
    has_queue = any(isinstance(handler, logging.handlers.QueueHandler) for handler in logger.handlers)
    if not has_queue:
        betterstack_handler = _build_betterstack_handler()
        if betterstack_handler is not None:
            global _queue_listener
            log_queue: queue.Queue = queue.Queue(-1)
            logger.addHandler(logging.handlers.QueueHandler(log_queue))
            # QueueListener's worker thread is a daemon thread, so an unstopped
            # listener never blocks process/test exit; keeping the reference lets
            # tests or shutdown hooks stop it cleanly if desired.
            _queue_listener = logging.handlers.QueueListener(log_queue, betterstack_handler)
            _queue_listener.start()
    logger.setLevel(level)
    return logger


def log_request(
    *,
    request_id: str,
    method: str,
    path: str,
    status_code: int,
    latency_ms: float,
    tokens: int = 0,
    user_id: str | None = None,
) -> None:
    """Emit one structured record for a completed HTTP request."""
    logger = configure_logging()
    logger.info(
        "request",
        extra={
            "fields": {
                "request_id": request_id,
                "method": method,
                "path": path,
                "status_code": status_code,
                "latency_ms": round(latency_ms, 2),
                "tokens": tokens,
                "user_id": user_id,
            }
        },
    )


_SERVICE_HANDLER_MARK = "_ai_lab_service_handler"


def configure_service_logging(level: int = logging.INFO) -> None:
    """JSON logs on stdout for the relay and the workers (everything that is not the API's request logger).

    The API logs through ``api.requests``; these processes log through ``ai_engineer_lab.*``, so the JSON
    handler goes on the root logger. Idempotent.
    """
    root = logging.getLogger()
    if not any(getattr(h, _SERVICE_HANDLER_MARK, False) for h in root.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(JsonFormatter())
        setattr(handler, _SERVICE_HANDLER_MARK, True)
        root.addHandler(handler)
    root.setLevel(level)
    # Chatty at INFO: one line per AMQP frame batch and per HTTP call would drown the job lines.
    for noisy in ("aiormq", "aio_pika", "httpx", "httpcore", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
