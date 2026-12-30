"""Check local dependencies without printing configuration secrets."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable

import httpx
import psycopg
import redis
from pydantic import ValidationError

from ai_engineer_lab.core.config import get_settings


def _ping_redis(url: str) -> None:
    with redis.Redis.from_url(url, socket_connect_timeout=5, socket_timeout=5) as client:
        assert client.ping()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--llm", action="store_true", help="Also execute a graph and log a smoke run"
    )
    args = parser.parse_args()
    try:
        settings = get_settings()
    except ValidationError as exc:
        print(f"Configuration invalid: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
    failures: list[str] = []

    def check(name: str, action: Callable[[], None]) -> None:
        try:
            action()
            print(f"PASS {name}")
        except Exception as exc:
            failures.append(name)
            print(f"FAIL {name}: {type(exc).__name__}; see docs/TROUBLESHOOTING.md")

    def database() -> None:
        with psycopg.connect(settings.postgres_tracking_uri, connect_timeout=5) as conn:
            assert conn.execute(
                "SELECT extversion FROM pg_extension WHERE extname='vector'"
            ).fetchone(), "pgvector not initialized"

    def cache() -> None:
        _ping_redis(settings.redis_url)

    def budgets() -> None:
        assert settings.redis_state_url is not None
        _ping_redis(settings.redis_state_url)

    def tracking() -> None:
        httpx.get(
            f"{settings.mlflow_tracking_uri.rstrip('/')}/health", timeout=10
        ).raise_for_status()

    def ollama() -> None:
        base = settings.ollama_base_url.rstrip("/").removesuffix("/v1")
        response = httpx.get(f"{base}/api/tags", timeout=10)
        response.raise_for_status()
        names = {model["name"] for model in response.json().get("models", [])}
        if settings.ollama_model not in names:
            print(f"Model missing: run ollama pull {settings.ollama_model} on the host.")
            raise RuntimeError("model missing")

    check("PostgreSQL + pgvector", database)
    check("Redis", cache)
    if settings.redis_state_url:  # the budgets have their own Redis (REDIS_STATE_URL)
        check("Redis (budgets and quotas)", budgets)
    check("MLflow HTTP", tracking)
    check("host Ollama model", ollama)
    if args.llm:

        def inference() -> None:
            from ai_engineer_lab.graphs.agent import run_agent

            result = run_agent(
                "Reply with one short greeting.",
                experiment_name="setup-smoke",
                answer_directly=True,
            )
            assert result.get("final_answer"), "empty model response"

        check("LangGraph -> MLflow gateway -> Ollama + tracking", inference)
    raise SystemExit(1 if failures else 0)


if __name__ == "__main__":
    main()
