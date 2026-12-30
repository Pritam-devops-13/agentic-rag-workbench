"""Prometheus metrics on the API replicas: RED signals with bounded label values."""

from __future__ import annotations

from types import SimpleNamespace

import anyio
import ai_engineer_lab.api.middleware as middleware
import ai_engineer_lab.authentication.middleware as auth_middleware
import pytest
from ai_engineer_lab.api.main import app
from ai_engineer_lab.api.metrics import UNMATCHED_ROUTE, MetricsMiddleware
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

pytestmark = pytest.mark.unit

STREAM_STEPS = 2
STREAM_STEP_SECONDS = 0.05


def sample(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


def requests_total(route: str, status: str, method: str = "GET") -> float:
    return sample("http_requests_total", method=method, route=route, status=status)


def all_samples(name: str) -> list[dict[str, str]]:
    return [s.labels for family in REGISTRY.collect() for s in family.samples if s.name == name]


def build_app() -> FastAPI:
    mini = FastAPI()

    @mini.get("/items/{item_id}")
    def item(item_id: str) -> dict:
        return {"item": item_id}

    @mini.get("/boom")
    def boom() -> dict:
        raise RuntimeError("unhandled")

    @mini.get("/inflight")
    def inflight() -> dict:
        return {"in_progress": sample("http_requests_in_progress")}

    @mini.get("/stream")
    async def stream() -> StreamingResponse:
        async def chunks():
            for _ in range(STREAM_STEPS):
                await anyio.sleep(STREAM_STEP_SECONDS)
                yield b"data: x\n\n"

        return StreamingResponse(chunks(), media_type="text/event-stream")

    @mini.get("/livez")
    def livez() -> dict:
        return {"status": "ok"}

    @mini.get("/metrics")
    def metrics() -> dict:
        return {}

    mini.add_middleware(MetricsMiddleware)
    return mini


@pytest.fixture
def mini() -> TestClient:
    return TestClient(build_app(), raise_server_exceptions=False)


# ── the middleware ───────────────────────────────────────────────────────────


def test_requests_are_labelled_by_route_template_not_raw_path(mini) -> None:
    before = requests_total("/items/{item_id}", "200")

    mini.get("/items/1")
    mini.get("/items/2")

    assert requests_total("/items/{item_id}", "200") == before + 2
    assert not any(
        s["route"] in {"/items/1", "/items/2"} for s in all_samples("http_requests_total")
    )


def test_paths_that_match_no_route_share_one_label(mini) -> None:
    before = requests_total(UNMATCHED_ROUTE, "404")

    mini.get("/wp-login.php")
    mini.get("/.env")

    assert requests_total(UNMATCHED_ROUTE, "404") == before + 2
    assert not any(
        s["route"] in {"/wp-login.php", "/.env"} for s in all_samples("http_requests_total")
    )


def test_an_unhandled_exception_is_counted_as_a_500(mini) -> None:
    before = requests_total("/boom", "500")
    baseline = sample("http_requests_in_progress")

    response = mini.get("/boom")

    assert response.status_code == 500
    assert requests_total("/boom", "500") == before + 1
    assert sample("http_requests_in_progress") == baseline


def test_in_progress_counts_the_request_being_served_and_returns_to_baseline(mini) -> None:
    baseline = sample("http_requests_in_progress")

    served = mini.get("/inflight").json()["in_progress"]

    assert served == baseline + 1
    assert sample("http_requests_in_progress") == baseline


def test_duration_covers_the_whole_stream_not_just_the_headers(mini) -> None:
    labels = {"method": "GET", "route": "/stream"}
    before = sample("http_request_duration_seconds_sum", **labels)

    mini.get("/stream")

    elapsed = sample("http_request_duration_seconds_sum", **labels) - before
    assert elapsed >= STREAM_STEPS * STREAM_STEP_SECONDS * 0.9


def test_unknown_http_methods_collapse_into_one_label(mini) -> None:
    before = requests_total("/items/{item_id}", "405", method="OTHER")

    response = mini.request("PROPFIND", "/items/1")

    assert response.status_code == 405
    assert requests_total("/items/{item_id}", "405", method="OTHER") == before + 1
    assert not any(s["method"] == "PROPFIND" for s in all_samples("http_requests_total"))


def test_probe_and_scrape_traffic_is_not_measured(mini) -> None:
    mini.get("/livez")
    mini.get("/metrics")

    routes = {s["route"] for s in all_samples("http_requests_total")}
    assert "/livez" not in routes
    assert "/metrics" not in routes


# ── the real app ─────────────────────────────────────────────────────────────


@pytest.fixture
def client(monkeypatch) -> TestClient:
    """Auth on, independent of the developer's .env: /metrics must stay reachable anyway."""
    on = lambda: SimpleNamespace(  # noqa: E731
        auth_enabled=True, environment="local", api_instance_name="api-test"
    )
    monkeypatch.setattr(middleware, "get_settings", on)
    monkeypatch.setattr(auth_middleware, "get_settings", on)
    app.dependency_overrides.clear()
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_metrics_endpoint_is_public_to_the_scraper_and_in_prometheus_format(client) -> None:
    response = client.get("/metrics")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    body = response.text
    for family in (
        "http_requests_total",
        "http_request_duration_seconds",
        "http_requests_in_progress",
        "chat_outcomes_total",
        "chat_estimated_tokens_total",
    ):
        assert f"# TYPE {family}" in body
    # prometheus_client's default collectors give per-replica CPU and memory for free.
    assert "process_resident_memory_bytes" in body


def test_metrics_endpoint_is_hidden_from_the_openapi_document() -> None:
    assert "/metrics" not in app.openapi()["paths"]


def route_total(route: str) -> float:
    return sum(
        sample("http_requests_total", **s)
        for s in all_samples("http_requests_total")
        if s["route"] == route
    )


def test_rejected_requests_are_attributed_to_the_route_they_targeted(client) -> None:
    # MetricsMiddleware is outermost, so a request the auth layer turns away is
    # counted, and counted against /chat/agent rather than as "unmatched": the
    # router never saw it, so the route is resolved by the middleware.
    targeted, unmatched = route_total("/chat/agent"), route_total(UNMATCHED_ROUTE)

    response = client.post("/chat/agent", json={})

    assert response.status_code in {401, 503}  # rejected before any route ran
    assert route_total("/chat/agent") == targeted + 1
    assert route_total(UNMATCHED_ROUTE) == unmatched


def test_a_wrong_method_on_a_real_path_keeps_the_route_label(client) -> None:
    before = route_total("/chat/agent")

    client.get("/chat/agent")  # the route only accepts POST

    assert route_total("/chat/agent") == before + 1


def test_the_real_stack_counts_unknown_paths_as_unmatched(client) -> None:
    before = route_total(UNMATCHED_ROUTE)

    client.get("/definitely-not-a-route")

    assert route_total(UNMATCHED_ROUTE) == before + 1
