from __future__ import annotations

import json
import logging
import logging.handlers

import pytest
from ai_engineer_lab.core.logging_config import (
    LOGGER_NAME,
    BetterStackHandler,
    JsonFormatter,
    _build_betterstack_handler,
    configure_logging,
    log_request,
)


class FakeSecretStr:
    def __init__(self, value: str) -> None:
        self._value = value

    def get_secret_value(self) -> str:
        return self._value


class FakeSettings:
    def __init__(self, token: str | None = None, host: str | None = None) -> None:
        self.betterstack_source_token = FakeSecretStr(token) if token else None
        self.betterstack_ingesting_host = host


@pytest.fixture
def reset_logger():
    """configure_logging() is idempotent per-process, which breaks tests that
    need to exercise both branches of its betterstack wiring — isolate each
    such test with a clean handler list."""
    logger = logging.getLogger(LOGGER_NAME)
    saved_handlers = logger.handlers[:]
    saved_propagate = logger.propagate
    logger.handlers = []
    yield logger
    logger.handlers = saved_handlers
    logger.propagate = saved_propagate


class _ListHandler(logging.Handler):
    """Captures records directly, since ``configure_logging()`` sets
    ``propagate = False`` on its logger — pytest's ``caplog`` (root-based)
    would never see anything emitted through it."""

    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


class TestJsonFormatter:
    def test_formats_record_as_valid_json(self) -> None:
        record = logging.LogRecord(
            name="api.requests",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="request",
            args=(),
            exc_info=None,
        )
        record.fields = {"request_id": "abc-123", "status_code": 200}

        formatted = JsonFormatter().format(record)
        payload = json.loads(formatted)

        assert payload["message"] == "request"
        assert payload["level"] == "INFO"
        assert payload["request_id"] == "abc-123"
        assert payload["status_code"] == 200
        assert "timestamp" in payload

    def test_formats_record_without_fields(self) -> None:
        record = logging.LogRecord(
            name="api.requests",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="plain",
            args=(),
            exc_info=None,
        )

        payload = json.loads(JsonFormatter().format(record))
        assert payload["message"] == "plain"


class TestLogRequest:
    def test_emits_one_structured_record(self) -> None:
        handler = _ListHandler()
        logger = configure_logging()
        logger.addHandler(handler)
        try:
            log_request(
                request_id="req-1",
                method="POST",
                path="/chat",
                status_code=200,
                latency_ms=123.456,
                tokens=42,
                user_id="alice",
            )
        finally:
            logger.removeHandler(handler)

        assert len(handler.records) == 1
        record = handler.records[0]
        assert record.fields == {
            "request_id": "req-1",
            "method": "POST",
            "path": "/chat",
            "status_code": 200,
            "latency_ms": 123.46,
            "tokens": 42,
            "user_id": "alice",
        }

    def test_defaults_tokens_and_user_id(self) -> None:
        handler = _ListHandler()
        logger = configure_logging()
        logger.addHandler(handler)
        try:
            log_request(
                request_id="req-2",
                method="GET",
                path="/health",
                status_code=200,
                latency_ms=1.0,
            )
        finally:
            logger.removeHandler(handler)

        record = handler.records[0]
        assert record.fields["tokens"] == 0
        assert record.fields["user_id"] is None


class TestBuildBetterstackHandler:
    def test_returns_none_when_not_configured(self, monkeypatch) -> None:
        import ai_engineer_lab.core.config as config_module

        monkeypatch.setattr(config_module, "get_settings", lambda: FakeSettings())

        assert _build_betterstack_handler() is None

    def test_returns_none_when_only_token_set(self, monkeypatch) -> None:
        import ai_engineer_lab.core.config as config_module

        monkeypatch.setattr(config_module, "get_settings", lambda: FakeSettings(token="tok"))

        assert _build_betterstack_handler() is None

    def test_returns_none_when_only_host_set(self, monkeypatch) -> None:
        import ai_engineer_lab.core.config as config_module

        monkeypatch.setattr(
            config_module, "get_settings", lambda: FakeSettings(host="xyz.betterstackdata.com")
        )

        assert _build_betterstack_handler() is None

    def test_returns_handler_when_both_set(self, monkeypatch) -> None:
        import ai_engineer_lab.core.config as config_module

        monkeypatch.setattr(
            config_module,
            "get_settings",
            lambda: FakeSettings(token="tok", host="xyz.betterstackdata.com"),
        )

        handler = _build_betterstack_handler()

        assert isinstance(handler, BetterStackHandler)
        assert handler._url == "https://xyz.betterstackdata.com"


def _make_record(fields: dict | None = None) -> logging.LogRecord:
    record = logging.LogRecord(
        name=LOGGER_NAME,
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="request",
        args=(),
        exc_info=None,
    )
    if fields is not None:
        record.fields = fields
    return record


class TestBetterStackHandler:
    def test_posts_formatted_record(self, monkeypatch) -> None:
        captured = {}

        def fake_urlopen(request, timeout=None):
            captured["url"] = request.full_url
            captured["method"] = request.get_method()
            captured["authorization"] = request.get_header("Authorization")
            captured["content_type"] = request.get_header("Content-type")
            captured["body"] = request.data
            captured["timeout"] = timeout

        monkeypatch.setattr("ai_engineer_lab.core.logging_config.urllib.request.urlopen", fake_urlopen)

        handler = BetterStackHandler("tok-123", "xyz.betterstackdata.com")
        handler.setFormatter(JsonFormatter())

        handler.emit(_make_record({"request_id": "req-9"}))

        assert captured["url"] == "https://xyz.betterstackdata.com"
        assert captured["method"] == "POST"
        assert captured["authorization"] == "Bearer tok-123"
        assert captured["content_type"] == "application/json"
        payload = json.loads(captured["body"])
        assert payload["request_id"] == "req-9"

    def test_swallows_exceptions(self, monkeypatch) -> None:
        def boom(request, timeout=None):
            raise OSError("network down")

        monkeypatch.setattr("ai_engineer_lab.core.logging_config.urllib.request.urlopen", boom)

        handler = BetterStackHandler("tok", "xyz.betterstackdata.com")
        handler.setFormatter(JsonFormatter())

        handler.emit(_make_record())  # must not raise


class TestConfigureLoggingBetterstackWiring:
    def test_adds_queue_handler_when_configured(self, monkeypatch, reset_logger) -> None:
        import ai_engineer_lab.core.config as config_module

        monkeypatch.setattr(
            config_module,
            "get_settings",
            lambda: FakeSettings(token="tok", host="xyz.betterstackdata.com"),
        )

        logger = configure_logging()

        assert any(isinstance(h, logging.handlers.QueueHandler) for h in logger.handlers)

    def test_no_queue_handler_when_not_configured(self, monkeypatch, reset_logger) -> None:
        import ai_engineer_lab.core.config as config_module

        monkeypatch.setattr(config_module, "get_settings", lambda: FakeSettings())

        logger = configure_logging()

        assert not any(isinstance(h, logging.handlers.QueueHandler) for h in logger.handlers)


class TestJobLogging:
    @staticmethod
    def _record(name: str = "ai_engineer_lab.messaging.worker", exc_info=None) -> logging.LogRecord:
        return logging.LogRecord(
            name=name,
            level=logging.WARNING,
            pathname=__file__,
            lineno=1,
            msg="job failed",
            args=(),
            exc_info=exc_info,
        )

    def test_a_bound_job_labels_every_line_and_unbinding_removes_it(self) -> None:
        from ai_engineer_lab.core.log_context import bind_log_fields, unbind_log_fields

        token = bind_log_fields(job_id="job_1", correlation_id="req-9", attempt=2, ignored=None)
        try:
            inside = json.loads(JsonFormatter().format(self._record()))
        finally:
            unbind_log_fields(token)
        outside = json.loads(JsonFormatter().format(self._record()))

        assert inside["job_id"] == "job_1" and inside["correlation_id"] == "req-9"
        assert inside["attempt"] == 2 and "ignored" not in inside
        assert "job_id" not in outside

    def test_the_job_labels_follow_the_work_into_a_thread(self) -> None:
        import asyncio

        from ai_engineer_lab.core.log_context import (
            bind_log_fields,
            current_log_fields,
            unbind_log_fields,
        )

        async def scenario() -> dict:
            token = bind_log_fields(job_id="job_2")
            try:
                return await asyncio.to_thread(current_log_fields)  # how a handler is run
            finally:
                unbind_log_fields(token)

        assert asyncio.run(scenario()) == {"job_id": "job_2"}

    def test_other_loggers_name_themselves_but_request_lines_keep_their_shape(self) -> None:
        worker_line = json.loads(JsonFormatter().format(self._record()))
        request_line = json.loads(JsonFormatter().format(self._record(name=LOGGER_NAME)))

        assert worker_line["logger"] == "ai_engineer_lab.messaging.worker"
        assert "logger" not in request_line

    def test_a_traceback_is_included_instead_of_silently_dropped(self) -> None:
        import sys

        try:
            raise RuntimeError("boom")
        except RuntimeError:
            record = self._record(exc_info=sys.exc_info())

        payload = json.loads(JsonFormatter().format(record))

        assert "RuntimeError: boom" in payload["exception"]

    def test_service_logging_is_installed_once_and_quiets_chatty_libraries(self) -> None:
        from ai_engineer_lab.core.logging_config import configure_service_logging

        root = logging.getLogger()
        before = root.handlers[:]
        level = root.level
        try:
            configure_service_logging()
            configure_service_logging()
            added = [h for h in root.handlers if h not in before]
            assert len(added) == 1 and isinstance(added[0].formatter, JsonFormatter)
            assert logging.getLogger("aiormq").level == logging.WARNING
        finally:
            root.handlers = before
            root.setLevel(level)
