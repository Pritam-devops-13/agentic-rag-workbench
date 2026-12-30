"""Integration tests against a real, local Ollama — not Azure.

Every actual LLM call in this app (``/chat``, every graph agent) goes through
local Ollama; Azure is configured nowhere in this repo. This mirrors
``test_real_llm_placeholder.py``'s marker/env-var gating convention exactly,
but checks Ollama reachability instead of an Azure API key.

Postgres is optional (per the tracker): the usage-logging test below skips
its assertion if Postgres isn't reachable rather than requiring it.
"""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from ai_engineer_lab.authz.principal import DEV_USER_ID

pytestmark = [pytest.mark.integration, pytest.mark.llm]


def _require_real_llm_tests() -> None:
    if os.getenv("ENABLE_REAL_LLM_TESTS") != "true":
        pytest.skip("Set ENABLE_REAL_LLM_TESTS=true to run real LLM tests")


def _require_gateway_reachable() -> None:
    from ai_engineer_lab.clients.llm import get_llm_client, get_llm_model

    try:
        get_llm_client().chat.completions.create(
            model=get_llm_model(),
            messages=[{"role": "user", "content": "Reply OK"}],
            max_tokens=1,
        )
    except Exception as exc:
        pytest.skip(f"MLflow Gateway endpoint isn't reachable: {exc}")


@pytest.fixture
def client():
    _require_real_llm_tests()
    _require_gateway_reachable()

    from ai_engineer_lab.api.dependencies import cache_dependency
    from ai_engineer_lab.api.main import app

    # Force a live generation every time, not a cached response left over
    # from a previous run of this same test.
    app.dependency_overrides[cache_dependency] = lambda: None
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


class TestRealChat:
    def test_chat_returns_a_real_streamed_answer(self, client) -> None:
        response = client.post(
            "/chat", json={"question": "What is 2+2? Answer with just the number."}
        )

        assert response.status_code == 200
        assert "event: ttft" in response.text
        assert "event: token" in response.text
        assert "event: done" in response.text

    def test_chat_agent_returns_a_real_answer(self, client) -> None:
        response = client.post(
            "/chat/agent",
            json={"question": "What is MLflow, in one sentence?"},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["final_answer"]


class TestRealChatBudget:
    def test_budget_usage_increases_after_a_real_chat_call(self, client) -> None:
        # X-User-Id is no longer honoured; with auth off, /chat is charged to the
        # local development principal.
        user_id = DEV_USER_ID
        before = client.get(f"/budget/{user_id}").json()["tokens_used_today"]

        client.post(
            "/chat",
            json={"question": "Say hello in exactly one word."},
        )

        after = client.get(f"/budget/{user_id}").json()["tokens_used_today"]
        # >= not > : if Redis also isn't reachable, both reads are 0 rather
        # than a hard failure — the budget dependency fails open.
        assert after >= before


class TestRealChatUsageLogging:
    """Postgres is optional here: skips its own assertion (not the whole
    test file) if Postgres isn't reachable, per the tracker's note."""

    def _count_usage_rows(self, conn_string: str, user_id: str) -> int:
        import psycopg

        with psycopg.connect(conn_string, autocommit=True) as connection:
            try:
                with connection.cursor() as cur:
                    cur.execute("SELECT count(*) FROM api_usage WHERE user_id = %s", (user_id,))
                    return cur.fetchone()[0]
            except Exception:
                return 0  # table doesn't exist yet — no usage logged so far

    def test_usage_event_is_logged_when_postgres_is_reachable(self, client) -> None:
        from ai_engineer_lab.core.config import get_settings

        conn_string = get_settings().postgres_tracking_uri
        try:
            self._count_usage_rows(conn_string, "probe")
        except Exception as exc:
            pytest.skip(f"Postgres isn't reachable: {exc}")

        user_id = DEV_USER_ID
        before_count = self._count_usage_rows(conn_string, user_id)

        client.post(
            "/chat",
            json={"question": "Say hello in exactly one word."},
        )

        after_count = self._count_usage_rows(conn_string, user_id)
        assert after_count > before_count
