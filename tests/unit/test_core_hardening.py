"""Regression tests for core hardening, concurrency, and deduplication."""

from __future__ import annotations

import ast
import contextvars
import json
import logging
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from ai_engineer_lab.core import (
    cache,
    config,
    feature_claims,
    log_context,
    logging_config,
    sentry,
    switches,
    token_allowance,
)

pytestmark = pytest.mark.unit


def test_switches_has_no_api_imports_and_prevents_stale_read_overwriting_set() -> None:
    source = Path(switches.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imports = [
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    ] + [
        node.module or ""
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
    ]
    assert not any(name.startswith("ai_engineer_lab.api") for name in imports)

    entered = threading.Event()
    release = threading.Event()
    stored: dict[str, str] = {}

    class SlowReadClient:
        def get(self, key: str) -> str | None:
            snapshot = stored.get(key)
            entered.set()
            release.wait(timeout=2.0)
            return snapshot

        def set(self, key: str, value: str) -> None:
            stored[key] = value

    switches.forget()
    switches.configure_redis_client_factory(lambda _s: SlowReadClient())
    try:
        reader_result: list[switches.SwitchState] = []
        thread = threading.Thread(
            target=lambda: reader_result.append(switches.switch_state("web_search", SimpleNamespace()))
        )
        thread.start()
        assert entered.wait(timeout=2.0)
        switches.set_switch("web_search", off=True, reason="incident", by="sup", settings=SimpleNamespace())
        release.set()
        thread.join(timeout=2.0)

        assert reader_result == [switches.SwitchState()]
        # The newer set_switch() value must survive the slower in-flight read finishing afterward.
        assert switches.switch_state("web_search", SimpleNamespace()).off is True
    finally:
        switches.configure_redis_client_factory(None)
        switches.forget()


def test_token_allowance_spend_is_thread_safe() -> None:
    with token_allowance.token_allowance(10_000) as allowance:
        barrier = threading.Barrier(8)

        def worker() -> None:
            barrier.wait()
            for _ in range(100):
                token_allowance.spend(5)

        contexts = [contextvars.copy_context() for _ in range(8)]
        threads = [threading.Thread(target=ctx.run, args=(worker,)) for ctx in contexts]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert allowance.snapshot_remaining() == 10_000 - 8 * 100 * 5


def test_tenant_ttl_cache_post_load_ttl_epoch_and_bounded_eviction() -> None:
    now = [10.0]
    ttl = cache.TenantTTLCache[str, str](5.0, clock=lambda: now[0], max_entries=2)

    def slow_load() -> str:
        now[0] = 14.0
        return "v1"

    assert ttl.get_or_load("t1", "k1", slow_load) == "v1"
    # TTL was measured from completion (14.0 + 5.0 = 19.0), not start (10.0 + 5.0 = 15.0).
    now[0] = 18.0
    assert ttl.get_or_load("t1", "k1", lambda: "v2") == "v1"

    # In-flight load started before invalidate() must not repopulate evicted data.
    def invalidated_load() -> str:
        ttl.invalidate("t1")
        return "stale"

    now[0] = 20.0
    assert ttl.get_or_load("t1", "k1", invalidated_load) == "stale"
    assert ttl.get_or_load("t1", "k1", lambda: "fresh") == "fresh"

    # Eviction keeps entries bounded at max_entries.
    ttl.get_or_load("t1", "k2", lambda: "a")
    ttl.get_or_load("t1", "k3", lambda: "b")
    assert len(ttl._entries) <= 2


def test_logging_config_skips_handler_build_when_queue_exists_and_protects_envelope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logger = logging.getLogger(logging_config.LOGGER_NAME)
    saved_handlers = logger.handlers[:]
    saved_propagate = logger.propagate
    built = 0

    def fake_build() -> logging_config.BetterStackHandler:
        nonlocal built
        built += 1
        return logging_config.BetterStackHandler("tok", "https://in.logs.betterstack.com/")

    monkeypatch.setattr(logging_config, "_build_betterstack_handler", fake_build)
    logger.handlers = []
    try:
        logging_config.configure_logging()
        logging_config.configure_logging()
        assert built == 1
    finally:
        logger.handlers = saved_handlers
        logger.propagate = saved_propagate

    handler = logging_config.BetterStackHandler("tok", "https://in.logs.betterstack.com/")
    assert handler._url == "https://in.logs.betterstack.com"
    with pytest.raises(ValueError, match="https"):
        logging_config.BetterStackHandler("tok", "http://in.logs.betterstack.com")

    record = logging.LogRecord(
        name=logging_config.LOGGER_NAME,
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="real message",
        args=(),
        exc_info=None,
    )
    record.fields = {"timestamp": "spoofed", "level": "DEBUG", "message": "spoofed", "ok": 1}
    payload = json.loads(logging_config.JsonFormatter().format(record))
    assert payload["message"] == "real message"
    assert payload["level"] == "INFO"
    assert payload["timestamp"] != "spoofed"
    assert payload["ok"] == 1


def test_sentry_scrubs_nested_query_string_mappings() -> None:
    event = {
        "request": {
            "query_string": {"ok": "1", "nested": {"code": "secret-code", "keep": "yes"}},
        }
    }
    cleaned = sentry.scrub_event(event, None)
    assert cleaned["request"]["query_string"] == {
        "ok": "1",
        "nested": {"code": sentry.REDACTED, "keep": "yes"},
    }


def test_config_parse_str_list_handles_json_csv_and_none() -> None:
    assert config.parse_str_list('["a", "b"]') == ["a", "b"]
    assert config.parse_str_list("a, b  c") == ["a", "b", "c"]
    assert config.parse_str_list("NONE", lowercase=True, none_means_empty=True) == []
    assert config.parse_str_list(["x"]) == ["x"]


def test_feature_claims_accepts_explicit_auth_enabled_override() -> None:
    record = {"feature_flags": ["hide-documents"], "permissions": ["documents:view"], "role": "admin"}
    assert feature_claims.feature_enabled(record, "documents", auth_enabled=False) is True
    assert feature_claims.feature_enabled(record, "documents", auth_enabled=True) is False
    assert feature_claims.access_admin(record, auth_enabled=False) is False
    assert feature_claims.menu_features(record, auth_enabled=True)["documents"] is False


def test_log_fields_context_manager_restores_previous_fields() -> None:
    with log_context.log_fields(outer="1"):
        with pytest.raises(RuntimeError), log_context.log_fields(inner="2", ignored=None):
            assert log_context.current_log_fields() == {"outer": "1", "inner": "2"}
            raise RuntimeError("boom")
        assert log_context.current_log_fields() == {"outer": "1"}
    assert log_context.current_log_fields() == {}
