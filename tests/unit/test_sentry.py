from __future__ import annotations

import asyncio
import logging
import sys
import types
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from ai_engineer_lab.api.errors import experiment_unavailable_handler, provider_problem_handler
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.core.log_context import bind_log_fields, unbind_log_fields
from ai_engineer_lab.core.sentry import (
    REDACTED,
    capture_exception,
    init_sentry,
    reset_sentry_state_for_tests,
    scrub_event,
    scrub_transaction,
    scrub_url,
)
from ai_engineer_lab.tracking.workspaces import ExperimentUnavailableError
from pydantic import SecretStr

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _reset_sentry():
    reset_sentry_state_for_tests()
    yield
    reset_sentry_state_for_tests()


def _fake_settings(**overrides) -> Settings:
    return Settings(_env_file=None, auth_enabled=False, **overrides)


def _install_fake_sentry(monkeypatch):
    fake = types.ModuleType("sentry_sdk")
    init_calls: list[dict] = []
    tags: dict[str, str] = {}
    captured: list[tuple[BaseException, dict[str, str]]] = []
    current_scope_tags: dict[str, str] = {}

    class _Scope:
        def __enter__(self):
            current_scope_tags.clear()
            return self

        def __exit__(self, *args):
            return False

        def set_tag(self, key: str, value: str) -> None:
            current_scope_tags[key] = value

    fake.init = lambda **kwargs: init_calls.append(kwargs)  # type: ignore[attr-defined]
    fake.set_tag = lambda key, value: tags.__setitem__(key, value)  # type: ignore[attr-defined]
    fake.new_scope = lambda: _Scope()  # type: ignore[attr-defined]
    fake.capture_exception = lambda exc: (  # type: ignore[attr-defined]
        captured.append((exc, dict(current_scope_tags))) or "evt-123"
    )

    integrations = types.ModuleType("sentry_sdk.integrations")
    fastapi_mod = types.ModuleType("sentry_sdk.integrations.fastapi")
    starlette_mod = types.ModuleType("sentry_sdk.integrations.starlette")
    logging_mod = types.ModuleType("sentry_sdk.integrations.logging")

    class _DummyIntegration:
        def __init__(self, *args, **kwargs) -> None:
            self.args = args
            self.kwargs = kwargs

    fastapi_mod.FastApiIntegration = _DummyIntegration  # type: ignore[attr-defined]
    starlette_mod.StarletteIntegration = _DummyIntegration  # type: ignore[attr-defined]
    logging_mod.LoggingIntegration = _DummyIntegration  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "sentry_sdk", fake)
    monkeypatch.setitem(sys.modules, "sentry_sdk.integrations", integrations)
    monkeypatch.setitem(sys.modules, "sentry_sdk.integrations.fastapi", fastapi_mod)
    monkeypatch.setitem(sys.modules, "sentry_sdk.integrations.starlette", starlette_mod)
    monkeypatch.setitem(sys.modules, "sentry_sdk.integrations.logging", logging_mod)

    return init_calls, tags, captured


class TestInitSentry:
    def test_disabled_when_dsn_unset_or_blank(self, monkeypatch) -> None:
        init_calls, _, _ = _install_fake_sentry(monkeypatch)

        assert init_sentry(_fake_settings(sentry_dsn=None), service="api") is False
        assert init_sentry(_fake_settings(sentry_dsn=SecretStr("   ")), service="api") is False
        assert init_calls == []

    def test_initializes_with_privacy_defaults_and_is_idempotent(self, monkeypatch) -> None:
        init_calls, tags, _ = _install_fake_sentry(monkeypatch)
        settings = _fake_settings(
            environment="local",
            sentry_dsn=SecretStr("https://public@sentry.example/1"),
            sentry_release="abc123",
            sentry_traces_sample_rate=0.1,
        )

        assert init_sentry(settings, service="api") is True
        assert init_sentry(settings, service="api") is True

        assert len(init_calls) == 1
        opts = init_calls[0]
        assert opts["dsn"] == "https://public@sentry.example/1"
        assert opts["environment"] == "local"
        assert opts["release"] == "abc123"
        assert opts["traces_sample_rate"] == 0.1
        dc = opts["data_collection"]
        assert dc["user_info"] is False
        assert dc["cookies"] == {"mode": "off"}
        assert dc["http_bodies"] == []
        assert dc["url_query_params"] == {"mode": "off"}
        assert dc["gen_ai"] == {"inputs": False, "outputs": False}
        assert dc["mcp"] == {"inputs": False, "outputs": False}
        assert dc["database_query_data"] is False
        assert dc["queues"] is False
        assert dc["stack_frame_variables"] is False
        assert opts["before_send"] is scrub_event
        assert opts["before_send_span"] is scrub_transaction
        logging_integration = opts["integrations"][2]
        assert logging_integration.kwargs == {"level": logging.INFO, "event_level": None}
        assert tags["service"] == "api"

    def test_sentry_environment_overrides_app_environment(self, monkeypatch) -> None:
        init_calls, _, _ = _install_fake_sentry(monkeypatch)
        settings = _fake_settings(
            environment="local",
            sentry_dsn=SecretStr("https://public@sentry.example/1"),
            sentry_environment="production",
        )

        assert init_sentry(settings, service="job-relay") is True
        assert init_calls[0]["environment"] == "production"

    def test_real_sentry_sdk_accepts_our_init_options(self, monkeypatch) -> None:
        import sentry_sdk
        from sentry_sdk.transport import Transport

        sent: list = []

        class _RecordingTransport(Transport):
            def capture_envelope(self, envelope) -> None:
                sent.append(envelope)

        monkeypatch.setattr(
            "sentry_sdk.client.make_transport", lambda options: _RecordingTransport(options)
        )
        prev_client = sentry_sdk.get_client()
        try:
            assert init_sentry(
                _fake_settings(
                    environment="local",
                    sentry_dsn=SecretStr("https://public@example.invalid/1"),
                    sentry_release="sha-1",
                ),
                service="api",
            )
            client = sentry_sdk.get_client()
            assert client.is_active()
            assert client.options["data_collection"]["user_info"] is False
            assert client.options["data_collection"]["http_bodies"] == []
            assert client.options["data_collection"]["stack_frame_variables"] is False
            assert client.options["data_collection"]["gen_ai"] == {
                "inputs": False,
                "outputs": False,
            }
            assert capture_exception(RuntimeError("smoke"), api_key="never-send") is not None
            assert len(sent) == 1
            event = sent[0].get_event()
            assert event["tags"]["api_key"] == REDACTED
            assert event["tags"]["service"] == "api"
            assert "user" not in event
        finally:
            sentry_sdk.get_global_scope().set_client(prev_client)


class TestScrubbing:
    def test_scrub_url_redacts_sensitive_query_params_only(self) -> None:
        url = "https://app.example/auth/callback?code=secret-code&state=csrf-state&page=2"
        scrubbed = scrub_url(url)
        assert "secret-code" not in scrubbed
        assert "csrf-state" not in scrubbed
        assert "page=2" in scrubbed

    def test_scrub_event_removes_bodies_cookies_secrets_and_pii(self) -> None:
        token = bind_log_fields(job_id="job_42", correlation_id="req-9", api_key="should-hide")
        try:
            event = {
                "request": {
                    "url": "https://app.example/auth/callback?code=abc&ok=1",
                    "query_string": "token=xyz&foo=bar",
                    "data": {"prompt": "private user text"},
                    "cookies": {"app_session": "super-secret"},
                    "headers": {
                        "Authorization": "Bearer jwt",
                        "Cookie": "app_session=super-secret",
                        "X-CSRF-Token": "csrf-val",
                        "User-Agent": "pytest",
                    },
                },
                "user": {"id": "user_1", "email": "alice@example.com", "ip_address": "1.2.3.4"},
                "extra": {"nested": {"password": "pw", "safe": "ok"}},
                "contexts": {"auth": {"sealed_session": "fernet", "role": "member"}},
                "tags": {"client_secret": "shh", "env": "prod"},
            }
            cleaned = scrub_event(event, {})
        finally:
            unbind_log_fields(token)

        req = cleaned["request"]
        assert "data" not in req
        assert "cookies" not in req
        assert req["headers"]["Authorization"] == REDACTED
        assert req["headers"]["Cookie"] == REDACTED
        assert req["headers"]["X-CSRF-Token"] == REDACTED
        assert req["headers"]["User-Agent"] == "pytest"
        assert "abc" not in req["url"] and "ok=1" in req["url"]
        assert "xyz" not in req["query_string"] and "foo=bar" in req["query_string"]
        assert cleaned["user"] == {"id": "user_1"}
        assert cleaned["extra"]["nested"] == {"password": REDACTED, "safe": "ok"}
        assert cleaned["contexts"]["auth"] == {"sealed_session": REDACTED, "role": "member"}
        assert cleaned["tags"]["client_secret"] == REDACTED
        assert cleaned["tags"]["env"] == "prod"
        assert cleaned["tags"]["job_id"] == "job_42"
        assert cleaned["tags"]["correlation_id"] == "req-9"
        assert cleaned["tags"]["api_key"] == REDACTED

    def test_scrub_event_drops_user_without_id(self) -> None:
        cleaned = scrub_event({"user": {"email": "alice@example.com"}}, {})
        assert "user" not in cleaned

    def test_scrub_transaction_scrubs_headers_and_query(self) -> None:
        tx = {
            "request": {
                "url": "https://app.example/api?access_token=topsecret",
                "headers": {"Authorization": "Bearer abc"},
            }
        }
        cleaned = scrub_transaction(tx, {})
        assert "topsecret" not in cleaned["request"]["url"]
        assert cleaned["request"]["headers"]["Authorization"] == REDACTED


class TestCaptureException:
    def test_noop_when_not_initialized(self, monkeypatch) -> None:
        _, _, captured = _install_fake_sentry(monkeypatch)
        assert capture_exception(RuntimeError("boom")) is None
        assert captured == []

    def test_forwards_exception_and_redacts_sensitive_tags(self, monkeypatch) -> None:
        _, _, captured = _install_fake_sentry(monkeypatch)
        init_sentry(_fake_settings(sentry_dsn=SecretStr("https://public@sentry.example/1")))
        err = RuntimeError("boom")

        event_id = capture_exception(err, job_type="ingest", auth_token="secret")

        assert event_id == "evt-123"
        assert len(captured) == 1
        assert captured[0][0] is err
        assert captured[0][1] == {"job_type": "ingest", "auth_token": REDACTED}


class TestErrorHandlerIntegration:
    def test_experiment_unavailable_handler_captures_exception(self, monkeypatch) -> None:
        mock_capture = MagicMock()
        monkeypatch.setattr("ai_engineer_lab.api.errors.capture_exception", mock_capture)
        request = SimpleNamespace(state=SimpleNamespace(request_id="req-503"))
        exc = ExperimentUnavailableError("deleted")

        response = asyncio.run(experiment_unavailable_handler(request, exc))  # type: ignore[arg-type]

        assert response.status_code == 503
        mock_capture.assert_called_once_with(
            exc, request_id="req-503", handler="experiment_unavailable"
        )

    def test_provider_problem_handler_captures_unknown_errors_only(self, monkeypatch) -> None:
        mock_capture = MagicMock()
        monkeypatch.setattr("ai_engineer_lab.api.errors.capture_exception", mock_capture)
        monkeypatch.setattr("ai_engineer_lab.api.errors.provider_problem", lambda _: None)
        request = SimpleNamespace(state=SimpleNamespace(request_id="req-500"))
        exc = RuntimeError("unexpected")

        response = asyncio.run(provider_problem_handler(request, exc))  # type: ignore[arg-type]

        assert response.status_code == 500
        mock_capture.assert_called_once_with(exc, request_id="req-500", handler="provider_problem")

    def test_provider_problem_handler_skips_expected_429_503(self, monkeypatch) -> None:
        mock_capture = MagicMock()
        monkeypatch.setattr("ai_engineer_lab.api.errors.capture_exception", mock_capture)
        monkeypatch.setattr(
            "ai_engineer_lab.api.errors.provider_problem",
            lambda _: SimpleNamespace(kind="busy", status=429, message="slow down", retry_after=5),
        )
        request = SimpleNamespace(state=SimpleNamespace(request_id="req-429"))

        response = asyncio.run(provider_problem_handler(request, RuntimeError("rate limit")))  # type: ignore[arg-type]

        assert response.status_code == 429
        mock_capture.assert_not_called()
