"""Static guards for the APISIX gateway and compose topology.

These cannot prove the gateway runs (that needs Docker; see
scripts/verify_apisix_gateway.py) but they pin the properties that are easy to
break by accident while editing YAML: nothing public except the gateway, the
Host header is preserved, no auth plugin steals Authorization, limits and
timeouts stay consistent with the app and its clients.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import yaml

from ai_engineer_lab.clients.http_errors import error_detail
from ai_engineer_lab.core.config import Settings

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
APISIX_YAML = ROOT / "docker" / "apisix" / "apisix.yaml"
APISIX_CONFIG = ROOT / "docker" / "apisix" / "config.yaml"
COMPOSE = ROOT / "docker" / "docker-compose.mlflow.yml"

# Plugins that read or replace the Authorization header or session cookie. The
# API's middleware is the only authority and rejects any non-Bearer
# Authorization outright, so none of these may ever front it.
AUTH_PLUGINS = {
    "jwt-auth",
    "key-auth",
    "basic-auth",
    "hmac-auth",
    "openid-connect",
    "forward-auth",
    "ldap-auth",
    "wolf-rbac",
    "authz-keycloak",
    "saml-auth",
    "cas-auth",
    "opa",
}
# Responses carry per-user data (Cache-Control: no-store) and no browser calls
# the API cross-origin, so neither plugin belongs here.
FORBIDDEN_PLUGINS = AUTH_PLUGINS | {"proxy-cache", "cors", "response-rewrite"}


@pytest.fixture(scope="module")
def gateway() -> dict:
    return yaml.safe_load(APISIX_YAML.read_text())


@pytest.fixture(scope="module")
def routes(gateway) -> dict[str, dict]:
    return {route["id"]: route for route in gateway["routes"]}


@pytest.fixture(scope="module")
def compose() -> dict:
    return yaml.safe_load(COMPOSE.read_text())


def _plugins_of(route: dict, gateway: dict) -> dict:
    merged: dict = {}
    config_id = route.get("plugin_config_id")
    if config_id:
        config = next(c for c in gateway["plugin_configs"] if c["id"] == config_id)
        merged.update(config["plugins"])
    merged.update(route.get("plugins", {}))
    return merged


# ── apisix.yaml structure ────────────────────────────────────────────────────


def test_apisix_yaml_ends_with_the_required_terminator() -> None:
    # Without a final "#END" line APISIX silently refuses to load the file.
    assert APISIX_YAML.read_text().rstrip().endswith("#END")


def test_ids_are_unique(gateway) -> None:
    for section in ("routes", "upstreams", "plugin_configs", "global_rules"):
        ids = [item["id"] for item in gateway[section]]
        assert len(ids) == len(set(ids)), section


def test_every_route_resolves_its_references(gateway) -> None:
    upstreams = {u["id"] for u in gateway["upstreams"]}
    configs = {c["id"] for c in gateway["plugin_configs"]}
    for route in gateway["routes"]:
        if "upstream_id" in route:
            assert route["upstream_id"] in upstreams, route["id"]
        if "plugin_config_id" in route:
            assert route["plugin_config_id"] in configs, route["id"]


def test_every_route_has_a_target_or_answers_itself(gateway) -> None:
    for route in gateway["routes"]:
        assert "upstream_id" in route or "fault-injection" in route.get("plugins", {}), route["id"]


def test_route_priorities_put_specific_routes_before_the_catch_all(routes) -> None:
    catch_all = routes["default"]
    assert catch_all["uri"] == "/*"
    assert catch_all["priority"] == 0
    for route_id, route in routes.items():
        if route_id != "default":
            assert route["priority"] > catch_all["priority"], route_id
    assert routes["eval-judge-stream"]["priority"] > routes["eval"]["priority"]


# ── upstream behaviour ───────────────────────────────────────────────────────


def test_login_depends_on_the_host_header_being_preserved(gateway) -> None:
    # /auth/login redirects when the Host it sees differs from AUTH_API_URL.
    for upstream in gateway["upstreams"]:
        assert upstream["pass_host"] == "pass"


def test_both_replicas_are_upstream_nodes(gateway) -> None:
    (upstream,) = gateway["upstreams"]
    assert set(upstream["nodes"]) == {"api:8001", "api-2:8001"}
    assert upstream["type"] == "roundrobin"


def test_active_health_check_uses_the_dependency_free_probe(gateway) -> None:
    # /health calls MLflow, whose client retries for minutes: probing it could
    # eject both replicas at once.
    (upstream,) = gateway["upstreams"]
    assert upstream["checks"]["active"]["http_path"] == "/livez"


def test_passive_checks_ignore_app_level_failures(gateway) -> None:
    (upstream,) = gateway["upstreams"]
    unhealthy = set(upstream["checks"]["passive"]["unhealthy"]["http_statuses"])
    # 500 would let one buggy route and 429 an app-level budget denial eject a
    # healthy replica.
    assert unhealthy == {502, 503, 504}


def test_upstream_connections_are_dropped_before_uvicorn_closes_them(gateway) -> None:
    (upstream,) = gateway["upstreams"]
    dockerfile = (ROOT / "docker" / "Dockerfile.agent").read_text()
    assert '"--timeout-keep-alive", "75"' in dockerfile
    assert upstream["keepalive_pool"]["idle_timeout"] < 75


def test_no_route_sets_retries_that_could_replay_a_post(gateway, routes) -> None:
    for upstream in gateway["upstreams"]:
        assert "retries" not in upstream
    for route in routes.values():
        assert "retries" not in route


# ── plugins ──────────────────────────────────────────────────────────────────


def test_no_authentication_cache_or_cors_plugin_is_used(gateway, routes) -> None:
    used: set[str] = set()
    for route in routes.values():
        used |= set(_plugins_of(route, gateway))
    for config in gateway["plugin_configs"]:
        used |= set(config["plugins"])
    for rule in gateway["global_rules"]:
        used |= set(rule["plugins"])
    assert used.isdisjoint(FORBIDDEN_PLUGINS), used & FORBIDDEN_PLUGINS


def test_streaming_routes_turn_response_buffering_off(routes) -> None:
    for route_id in ("chat-stream", "eval-judge-stream"):
        plugin = routes[route_id]["plugins"]["proxy-buffering"]
        assert plugin["disable_proxy_buffering"] is True, route_id


def test_an_agents_streamed_steps_go_through_the_unbuffered_streaming_route_not_the_blocking_one(routes) -> None:
    stream_uris = set(routes["chat-stream"].get("uris", [routes["chat-stream"].get("uri")]))
    blocking_uris = set(routes["llm-blocking"]["uris"])

    assert "/chat/agent/stream" in stream_uris and "/chat" in stream_uris
    assert "/chat/agent/stream" not in blocking_uris and "/chat/agent" in blocking_uris  # the plain run stays blocking


def test_global_rules_add_request_ids_and_metrics(gateway) -> None:
    (rule,) = gateway["global_rules"]
    assert rule["plugins"]["request-id"]["header_name"] == "X-Request-Id"
    # The app echoes the id it actually used (after sanitizing). The gateway
    # echoing the raw inbound value as well would contradict the app's logs.
    assert rule["plugins"]["request-id"]["include_in_response"] is False
    assert "prometheus" in rule["plugins"]


def test_every_route_strips_a_client_supplied_user_id_header(gateway, routes) -> None:
    for route_id, route in routes.items():
        if "upstream_id" not in route:
            continue
        plugins = _plugins_of(route, gateway)
        assert plugins["proxy-rewrite"]["headers"]["remove"] == ["X-User-Id"], route_id


def test_liveness_probe_is_not_public(routes) -> None:
    route = routes["livez-blocked"]
    assert route["uri"] == "/livez"
    assert "upstream_id" not in route
    assert route["plugins"]["fault-injection"]["abort"]["http_status"] == 404


def test_replica_metrics_are_not_public(routes) -> None:
    # The replicas serve /metrics unauthenticated for Prometheus. The catch-all
    # route would proxy it to the public, so it needs its own blocking route.
    route = routes["metrics-blocked"]
    assert route["uri"] == "/metrics"
    assert "upstream_id" not in route
    assert route["priority"] > routes["default"]["priority"]
    assert route["plugins"]["fault-injection"]["abort"]["http_status"] == 404


def test_llm_routes_are_capped_and_rate_limited_per_session(routes) -> None:
    for route_id in ("chat-stream", "llm-blocking"):
        plugins = routes[route_id]["plugins"]
        assert plugins["limit-conn"]["conn"] >= 1, route_id
        limit_req = plugins["limit-req"]
        assert limit_req["key_type"] == "var_combination", route_id
        # The UI proxy calls the API from its own server, so one client IP stands
        # for every user: the key must identify the session, not the address.
        assert "$cookie_app_session" in limit_req["key"], route_id
        assert "$http_authorization" in limit_req["key"], route_id


def test_a_rate_limit_key_never_holds_the_whole_cookie_header(routes) -> None:
    # Keyed on the whole Cookie header, a caller who adds or changes any unrelated cookie gets a fresh bucket each time.
    for route_id, route in routes.items():
        limit_req = route.get("plugins", {}).get("limit-req")
        if limit_req is not None:
            assert "$http_cookie" not in limit_req.get("key", ""), route_id


def test_the_cookie_the_rate_limit_keys_on_is_the_sessions(routes) -> None:
    from ai_engineer_lab.authentication.service import SESSION_COOKIE

    for route_id in ("chat-stream", "llm-blocking"):
        assert f"$cookie_{SESSION_COOKIE}" in routes[route_id]["plugins"]["limit-req"]["key"]


def test_one_person_cannot_hold_every_gateway_concurrency_slot(routes) -> None:
    # limit-conn is one bucket for everyone (the model box is what it protects), so the fairness between people is the
    # API's cap on how many model requests one person may have running. It must stay below the gateway's caps, or a
    # single person can still use them all.
    per_person = Settings(_env_file=None).user_max_concurrent_requests
    assert per_person > 0
    for route_id in ("chat-stream", "llm-blocking"):
        assert per_person < routes[route_id]["plugins"]["limit-conn"]["conn"], route_id


def test_the_per_node_flood_limit_is_only_used_while_there_is_one_gateway(gateway, compose) -> None:
    # limit-count with policy local counts per gateway node; a second node would double the allowance.
    gateways = {
        name: service
        for name, service in compose["services"].items()
        if str(service.get("image", "")).startswith("apache/apisix")
    }
    baseline = next(c for c in gateway["plugin_configs"] if c["id"] == "baseline")
    if baseline["plugins"]["limit-count"]["policy"] == "local":
        assert len(gateways) == 1
        assert all(
            service.get("deploy", {}).get("replicas", 1) == 1 for service in gateways.values()
        )


def test_every_route_that_calls_a_model_is_capped_at_the_gateway(routes) -> None:
    # A new model-calling route that the gateway does not name falls through to the catch-all,
    # which has no concurrency cap and the short default timeout.
    from fastapi.routing import APIRoute

    from ai_engineer_lab.api.authz_deps import AUTHZ_ACTION_ATTR
    from ai_engineer_lab.api.main import app
    from ai_engineer_lab.authz import Action

    model_actions = {
        Action.CHAT_CREATE,
        Action.AGENT_RUN,
        Action.PROMPT_RUN,
        Action.DOCUMENT_QUERY,
    }

    def actions(dependant) -> set:
        found = set()
        for dependency in dependant.dependencies:
            action = getattr(dependency.call, AUTHZ_ACTION_ATTR, None)
            if action is not None:
                found.add(action)
            found |= actions(dependency)
        return found

    capped: set[str] = set()
    for route in routes.values():
        if "limit-conn" in route.get("plugins", {}):
            capped |= set(route.get("uris") or [route["uri"]])

    # Routes that share an action with the model-calling ones but never ask a model (the picker's list of models).
    asks_no_model = {"/chat/models"}
    model_paths = {
        route.path
        for route in app.routes
        if isinstance(route, APIRoute) and actions(route.dependant) & model_actions
    } - asks_no_model
    assert model_paths  # the walk found the routes it is meant to guard
    assert model_paths - capped == set()


def _rejection_messages(gateway, routes) -> list[tuple[str, str, str]]:
    found = []
    for route_id, route in routes.items():
        for name, conf in _plugins_of(route, gateway).items():
            if name in {"limit-req", "limit-conn", "limit-count"}:
                found.append((route_id, name, conf))
    return found


def test_rejections_answer_429_with_a_plain_text_message(gateway, routes) -> None:
    # APISIX wraps rejected_msg as {"error_msg": "<rejected_msg>"}. A message that is itself
    # JSON arrives double-encoded and UI clients would show raw braces.
    plugins = _rejection_messages(gateway, routes)
    assert plugins
    for route_id, name, conf in plugins:
        assert conf["rejected_code"] == 429, (route_id, name)
        message = conf["rejected_msg"]
        assert isinstance(message, str) and message.strip(), (route_id, name)
        assert not message.lstrip().startswith(("{", "[")), (route_id, name)


def test_every_rejection_message_reaches_the_user_unchanged(gateway, routes) -> None:
    # The body APISIX really sends was captured from a live gateway:
    # {"error_msg": "<rejected_msg>"} with Content-Type text/plain.
    for route_id, name, conf in _rejection_messages(gateway, routes):
        body = httpx.Response(429, json={"error_msg": conf["rejected_msg"]})
        assert error_detail(body) == conf["rejected_msg"], (route_id, name)


# ── consistency with the app and its clients ─────────────────────────────────


def test_upload_limit_sits_just_above_the_app_limit(routes) -> None:
    app_limit = Settings(_env_file=None).rag_max_file_bytes
    gateway_limit = routes["rag-upload"]["plugins"]["client-control"]["max_body_size"]
    assert app_limit < gateway_limit <= app_limit + 4 * 1024 * 1024


def test_read_timeouts_cover_the_slowest_workflows(routes) -> None:
    # RAG queries can include retrieval and generation; agent requests can
    # include routing, tool execution, retries, and final generation.
    assert routes["llm-blocking"]["timeout"]["read"] >= 180
    assert routes["chat-stream"]["timeout"]["read"] >= 120
    assert routes["rag-upload"]["timeout"]["read"] >= 120


def test_every_route_with_a_body_has_an_explicit_size_limit(gateway, routes) -> None:
    for route_id, route in routes.items():
        if "upstream_id" not in route:
            continue
        assert "client-control" in _plugins_of(route, gateway), route_id


# ── compose topology ─────────────────────────────────────────────────────────


def _published(service: dict) -> list[str]:
    return [str(port) for port in service.get("ports", [])]


def test_only_the_gateway_publishes_a_non_loopback_port(compose) -> None:
    for name, service in compose["services"].items():
        for port in _published(service):
            if name == "apisix" and not port.startswith("127.0.0.1:"):
                continue
            assert port.startswith("127.0.0.1:"), f"{name} publishes {port} on all interfaces"


def test_the_gateway_publishes_the_port_the_auth_urls_expect(compose) -> None:
    published = _published(compose["services"]["apisix"])
    assert "127.0.0.1:${GATEWAY_PORT:-8000}:9080" in published
    environment = compose["x-api-environment"]
    assert environment["AUTH_API_URL"].startswith("${AUTH_API_URL:-http://localhost:8000")
    assert "localhost:8000/auth/callback" in environment["WORKOS_REDIRECT_URI"]


def test_traces_are_exported_in_the_thread_that_holds_the_organization_workspace(compose) -> None:
    # With the default background exporter the workspace is read from a process-wide variable
    # when the export happens, which can already belong to another organization.
    environment = compose["x-api-environment"]
    assert environment["MLFLOW_ENABLE_ASYNC_TRACE_LOGGING"] == "false"
    for replica in ("api", "api-2"):
        assert (
            compose["services"][replica]["environment"]["MLFLOW_ENABLE_ASYNC_TRACE_LOGGING"]
            == "false"
        )


def test_api_replicas_are_internal_only_and_share_one_image(compose) -> None:
    api, api_2 = compose["services"]["api"], compose["services"]["api-2"]
    for service in (api, api_2):
        assert "ports" not in service
        assert service["expose"] == ["8001"]
        assert "/livez" in " ".join(service["healthcheck"]["test"])
    assert api["image"] == api_2["image"]
    assert api["environment"]["API_INSTANCE_NAME"] == "api"
    assert api_2["environment"]["API_INSTANCE_NAME"] == "api-2"
    # Everything except the instance name is shared.
    shared = {k: v for k, v in api["environment"].items() if k != "API_INSTANCE_NAME"}
    assert shared == {k: v for k, v in api_2["environment"].items() if k != "API_INSTANCE_NAME"}


def test_gateway_waits_for_both_replicas_to_be_healthy(compose) -> None:
    depends = compose["services"]["apisix"]["depends_on"]
    assert depends["api"]["condition"] == "service_healthy"
    assert depends["api-2"]["condition"] == "service_healthy"


def test_gateway_mounts_both_config_files_read_only(compose) -> None:
    volumes = compose["services"]["apisix"]["volumes"]
    assert any(v.startswith("./apisix/config.yaml:") and v.endswith(":ro") for v in volumes)
    assert any(v.startswith("./apisix/apisix.yaml:") and v.endswith(":ro") for v in volumes)


def test_gateway_image_is_pinned_to_a_version_with_proxy_buffering(compose) -> None:
    image = compose["services"]["apisix"]["image"]
    assert image.startswith("apache/apisix:")
    assert "latest" not in image
    # proxy-buffering arrived in 3.17.0.
    version = image.split(":${APISIX_VERSION:-", 1)[1].split("}", 1)[0].split("-")[0]
    assert tuple(int(part) for part in version.split(".")) >= (3, 17, 0)


def test_apisix_config_runs_standalone_with_the_yaml_provider() -> None:
    config = yaml.safe_load(APISIX_CONFIG.read_text())
    assert config["deployment"]["role"] == "data_plane"
    assert config["deployment"]["role_data_plane"]["config_provider"] == "yaml"
    assert config["plugin_attr"]["prometheus"]["export_addr"]["port"] == 9091


def test_latency_buckets_reach_the_longest_route_timeout(routes) -> None:
    # Past the last bucket every slow request lands in +Inf, so a p95 for the
    # streaming and evaluation routes could not be computed.
    buckets = yaml.safe_load(APISIX_CONFIG.read_text())["plugin_attr"]["prometheus"][
        "default_buckets"
    ]
    assert buckets == sorted(buckets)
    longest_read_ms = max(r["timeout"]["read"] for r in routes.values() if "timeout" in r) * 1000
    assert buckets[-1] >= longest_read_ms


# ── the limiter's Redis (W5) ─────────────────────────────────────────────────


def _redis_policy(compose: dict, service: str) -> str:
    command = compose["services"][service]["command"]
    return command[command.index("--maxmemory-policy") + 1]


def test_the_limiters_redis_never_evicts_and_the_cache_may(compose) -> None:
    # Budgets and quotas in a Redis that evicts under memory pressure are forgotten without a word: the person's day
    # starts again from zero. The cache is the one that is allowed to drop keys.
    assert _redis_policy(compose, "redis-state") == "noeviction"
    assert _redis_policy(compose, "redis") == "allkeys-lru"


def test_the_api_counts_in_the_state_redis_and_waits_for_it(compose) -> None:
    env = compose["x-api-environment"]
    host = lambda url: url.split("//", 1)[1].split(":", 1)[0]  # noqa: E731
    assert host(env["REDIS_STATE_URL"]) == "redis-state"
    assert host(env["REDIS_URL"]) == "redis"
    assert compose["x-api-service"]["depends_on"]["redis-state"]["condition"] == "service_healthy"


def test_the_state_redis_keeps_its_data_and_is_not_published(compose) -> None:
    service = compose["services"]["redis-state"]
    assert "--appendonly" in service["command"] and "redis_state_data" in compose["volumes"]
    assert "ports" not in service


def test_every_limiter_setting_compose_names_is_a_real_setting_with_the_same_default(
    compose,
) -> None:
    import re

    env = compose["x-api-environment"]
    names = [
        "REDIS_TIMEOUT_SECONDS",
        "REDIS_RETRY_SECONDS",
        "BUDGET_RESERVE_TOKENS",
        "USER_MAX_CONCURRENT_REQUESTS",
        "INFLIGHT_TTL_SECONDS",
        "INFLIGHT_MAX_SECONDS",
        "AGENT_STREAM_MAX_CONCURRENCY",
        "TENANT_MAX_CONCURRENT_REQUESTS",
        "LLM_MAX_RETRIES",
        "LLM_BREAKER_FAILURES",
        "LLM_BREAKER_OPEN_SECONDS",
    ]
    defaults = Settings(_env_file=None)
    for name in names:
        # The API containers read no .env of their own: a setting not named here keeps its default whatever .env says.
        default = re.fullmatch(r"\$\{" + name + r":-([^}]*)\}", str(env[name]))
        assert default, name
        assert default.group(1) == str(getattr(defaults, name.lower())), name
    assert "redis_state_url" in Settings.model_fields


# ── shutting an API replica down ─────────────────────────────────────────────

DOCKERFILE_AGENT = ROOT / "docker" / "Dockerfile.agent"
RELEASE_SCRIPT = ROOT / "scripts" / "release.py"


def _uvicorn_graceful_seconds() -> int:
    """The ``--timeout-graceful-shutdown`` of the API image's start command."""
    import json

    for line in DOCKERFILE_AGENT.read_text().splitlines():
        if line.startswith("CMD") and "uvicorn" in line:
            command = json.loads(line[len("CMD") :].strip())
            assert "--timeout-graceful-shutdown" in command, "uvicorn would wait for ever on SIGTERM"
            return int(command[command.index("--timeout-graceful-shutdown") + 1])
    raise AssertionError("no uvicorn start command in docker/Dockerfile.agent")


def _stop_grace_seconds(service: dict) -> int:
    import re

    match = re.fullmatch(r"(\d+)s", str(service.get("stop_grace_period", "")))
    assert match, "an API replica must set stop_grace_period in whole seconds, such as 105s"
    return int(match.group(1))


def test_a_stopping_replica_gets_longer_than_uvicorn_waits_for_its_streams(compose) -> None:
    # Docker sends SIGTERM, waits stop_grace_period, then SIGKILL. uvicorn needs its own wait plus a little for its cleanup (releasing
    # reservations, closing pools) after it cancels what is left. A shorter Docker wait would kill the process before any of that ran.
    graceful = _uvicorn_graceful_seconds()
    for name in ("api", "api-2"):
        assert _stop_grace_seconds(compose["services"][name]) >= graceful + 10, name


def test_a_replica_stop_cannot_outlast_the_release_scripts_wait(compose) -> None:
    # scripts/release.py recreates one replica at a time and waits WAIT_TIMEOUT for it to be healthy; a stop that took most of that
    # would make a healthy deploy look failed and roll it back.
    import re

    found = re.search(r"^WAIT_TIMEOUT\s*=\s*(\d+)", RELEASE_SCRIPT.read_text(), re.MULTILINE)
    assert found, "WAIT_TIMEOUT not found in scripts/release.py"
    for name in ("api", "api-2"):
        assert _stop_grace_seconds(compose["services"][name]) + 60 <= int(found.group(1)), name
