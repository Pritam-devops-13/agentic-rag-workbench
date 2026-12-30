"""Static guards for the monitoring stack (Prometheus, Grafana, exporters).

These cannot prove the stack runs (that needs Docker). They pin what is easy to break
silently while editing YAML or JSON: scrape targets that no longer match a service,
dashboards that query a metric that does not exist, alert rules naming a gateway route
that was renamed, an exposed port. The alert *logic* is covered separately by
``promtool test rules docker/prometheus/tests/alerts_test.yml``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml
from ai_engineer_lab.api import metrics as api_metrics
from prometheus_client import REGISTRY

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
DOCKER = ROOT / "docker"
MAIN_COMPOSE = DOCKER / "docker-compose.mlflow.yml"
MONITORING_COMPOSE = DOCKER / "docker-compose.monitoring.yml"
PROMETHEUS_YML = DOCKER / "prometheus" / "prometheus.yml"
ALERT_RULES = DOCKER / "prometheus" / "rules" / "alerts.yml"
ALERT_TESTS = DOCKER / "prometheus" / "tests" / "alerts_test.yml"
DATASOURCE_YML = DOCKER / "grafana" / "provisioning" / "datasources" / "prometheus.yml"
PROVIDER_YML = DOCKER / "grafana" / "provisioning" / "dashboards" / "dashboards.yml"
DASHBOARD_DIR = DOCKER / "grafana" / "dashboards"
APISIX_YAML = DOCKER / "apisix" / "apisix.yaml"
APISIX_CONFIG = DOCKER / "apisix" / "config.yaml"
MONITORING_DOC = ROOT / "docs" / "monitoring.md"

# Metric names the dashboards and rules may use, each confirmed in the source of the
# exporter at the version pinned in docker-compose.monitoring.yml (APISIX 3.19.0
# exporter.lua, redis_exporter v1.93.0, postgres_exporter v0.20.1, cAdvisor v0.60.6,
# blackbox_exporter, prometheus_client). The API's own http_* series are not listed
# here: they are read from the live registry below.
EXPORTED_METRICS = {
    # APISIX prometheus plugin
    "apisix_http_status",
    "apisix_http_latency",
    "apisix_bandwidth",
    "apisix_http_requests_total",
    "apisix_nginx_http_current_connections",
    "apisix_upstream_status",
    "apisix_node_info",
    # prometheus_client default collectors
    "process_cpu_seconds_total",
    "process_resident_memory_bytes",
    "process_open_fds",
    "process_max_fds",
    "process_start_time_seconds",
    "python_gc_collections_total",
    # redis_exporter
    "redis_up",
    "redis_commands_processed_total",
    "redis_memory_used_bytes",
    "redis_memory_max_bytes",
    "redis_keyspace_hits_total",
    "redis_keyspace_misses_total",
    "redis_evicted_keys_total",
    "redis_expired_keys_total",
    "redis_connected_clients",
    "redis_db_keys",
    # postgres_exporter
    "pg_up",
    "pg_stat_activity_count",
    "pg_settings_max_connections",
    "pg_stat_database_xact_commit",
    "pg_stat_database_xact_rollback",
    "pg_stat_database_blks_hit",
    "pg_stat_database_blks_read",
    "pg_stat_database_tup_inserted",
    "pg_stat_database_tup_updated",
    "pg_stat_database_tup_deleted",
    "pg_stat_database_deadlocks",
    "pg_stat_database_temp_files",
    "pg_database_size_bytes",
    # blackbox_exporter
    "probe_success",
    "probe_duration_seconds",
    # cAdvisor
    "container_cpu_usage_seconds_total",
    "container_memory_working_set_bytes",
    "container_network_receive_bytes_total",
    "container_network_transmit_bytes_total",
    "container_start_time_seconds",
    # Prometheus itself
    "prometheus_rule_evaluation_failures_total",
    # RabbitMQ (rabbitmq_prometheus 4.4.0: /metrics, and /metrics/detailed?family=queue_coarse_metrics&family=queue_metrics).
    # tests/integration/test_broker_metrics.py confirms each of these against a real broker.
    "rabbitmq_alarms_memory_used_watermark",
    "rabbitmq_alarms_free_disk_space_watermark",
    "rabbitmq_connections",
    "rabbitmq_consumers",
    "rabbitmq_detailed_queue_messages_ready",
}
HISTOGRAMS = {
    "apisix_http_latency",
    "http_request_duration_seconds",
    "limiter_redis_seconds",
    "provider_attempt_seconds",
    "job_duration_seconds",
    "job_queue_wait_seconds",
}


def _app_metric_names() -> set[str]:
    """The API's own series, read from the live registry rather than listed by hand."""
    names = set()
    for family in REGISTRY.collect():
        if family.name.startswith(("http_request", "chat_", "limiter_", "provider_")):
            # prometheus_client keeps counter family names without the _total suffix.
            names.add(family.name + "_total" if family.type == "counter" else family.name)
    return names


def _job_metric_names() -> set[str]:
    """The relay's and workers' series, read from their own registry rather than listed by hand."""
    from ai_engineer_lab.messaging import metrics as job_metrics

    return {
        family.name + "_total" if family.type == "counter" else family.name
        for family in job_metrics.REGISTRY.collect()
    }


APP_METRICS = _app_metric_names()
JOB_METRICS = _job_metric_names()

_METRIC_PREFIXES = (
    "apisix_",
    "limiter_",
    "provider_",
    "http_",
    "chat_",
    "process_",
    "python_",
    "redis_",
    "pg_",
    "probe_",
    "container_",
    "prometheus_",
    "rabbitmq_",
    "jobs_",
    # not a bare "job_": that would take the label name job_type for a metric
    "job_duration_",
    "job_queue_",
    "job_retries_",
    "outbox_",
    "relay_",
    "worker_",
    "dead_",
    "reconciler_",
)
_IDENTIFIER = re.compile(r"[A-Za-z_:][A-Za-z0-9_:]*")


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text())


def _metric_names(expr: str) -> set[str]:
    """Metric names used in a PromQL expression (label names and functions excluded)."""
    names: set[str] = set()
    for match in _IDENTIFIER.finditer(expr):
        name, end = match.group(), match.end()
        if name.startswith("container_label_"):
            continue  # a cAdvisor label, not a metric
        followed_by_matcher = re.match(r"\s*(=~|!~|!=|=)", expr[end:])
        is_selector_name = name in {"up", "ALERTS"} and expr[end : end + 1] == "{"
        if (name.startswith(_METRIC_PREFIXES) or is_selector_name) and not followed_by_matcher:
            names.add(name)
    return names


def _base_metric(name: str) -> str:
    for suffix in ("_bucket", "_sum", "_count"):
        if name.endswith(suffix) and name[: -len(suffix)] in HISTOGRAMS:
            return name[: -len(suffix)]
    return name


def _known_metric(name: str) -> bool:
    return _base_metric(name) in EXPORTED_METRICS | APP_METRICS | JOB_METRICS | {"up", "ALERTS"}


@pytest.fixture(scope="module")
def main_compose() -> dict:
    return _load(MAIN_COMPOSE)


@pytest.fixture(scope="module")
def monitoring() -> dict:
    return _load(MONITORING_COMPOSE)


@pytest.fixture(scope="module")
def prometheus() -> dict:
    return _load(PROMETHEUS_YML)


@pytest.fixture(scope="module")
def rules() -> list[dict]:
    return [rule for group in _load(ALERT_RULES)["groups"] for rule in group["rules"]]


@pytest.fixture(scope="module")
def dashboards() -> dict[str, dict]:
    return {
        path.name: json.loads(path.read_text()) for path in sorted(DASHBOARD_DIR.glob("*.json"))
    }


def _panels(dashboard: dict) -> list[dict]:
    return [p for p in dashboard["panels"] if p["type"] != "row"]


def _expressions(dashboard: dict) -> list[str]:
    return [t["expr"] for p in _panels(dashboard) for t in p.get("targets", [])]


# ── the metric names guard itself ────────────────────────────────────────────


def test_metric_name_extraction_ignores_labels_and_functions() -> None:
    expr = (
        "sum by (container_label_com_docker_compose_service, route) "
        '(rate(http_requests_total{route=~"x",status!="500"}[5m])) and up{job="api"}'
    )
    assert _metric_names(expr) == {"http_requests_total", "up"}


def test_the_apps_own_series_are_what_the_dashboards_and_rules_expect() -> None:
    assert api_metrics.REQUESTS and api_metrics.DURATION and api_metrics.IN_PROGRESS
    assert api_metrics.CHAT_OUTCOMES and api_metrics.CHAT_TOKENS
    expected = {
        "chat_guardrail_events_total",
        "chat_quota_denied_total",
        "http_requests_total",
        "http_request_duration_seconds",
        "http_requests_in_progress",
        "chat_outcomes_total",
        "chat_estimated_tokens_total",
        "limiter_fail_open_total",
        "limiter_redis_seconds",
        "limiter_breaker_open",
        "limiter_provider_utilization_ratio",
        "provider_problems_total",
        "provider_calls_total",
        "provider_attempts_total",
        "provider_attempt_seconds",
        "provider_breaker_open",
        "provider_breaker_opened_total",
    }
    assert expected == APP_METRICS


# ── compose overlay ──────────────────────────────────────────────────────────


def test_overlay_adds_the_expected_services(monitoring) -> None:
    assert set(monitoring["services"]) == {
        "prometheus",
        "alertmanager",
        "grafana",
        "redis-exporter",
        "redis-state-exporter",
        "postgres-exporter",
        "blackbox",
        "cadvisor",
    }


def test_every_image_is_pinned_to_a_version(monitoring) -> None:
    for name, service in monitoring["services"].items():
        tag = service["image"].rsplit(":", 1)[-1]
        assert re.match(r"v?\d+\.\d+\.\d+", tag), f"{name}: {service['image']}"
        assert tag != "latest", name


def test_only_the_uis_publish_ports_and_only_on_loopback(monitoring) -> None:
    for name, service in monitoring["services"].items():
        ports = [str(p) for p in service.get("ports", [])]
        if name in {"prometheus", "alertmanager", "grafana"}:
            assert ports and all(p.startswith("127.0.0.1:") for p in ports), name
        else:
            assert not ports, f"{name} must not publish a port"


def test_overlay_ports_do_not_collide_with_the_main_stack(main_compose, monitoring) -> None:
    def host_ports(compose: dict) -> list[str]:
        found = []
        for service in compose["services"].values():
            for port in service.get("ports", []):
                found.append(re.sub(r"\$\{[A-Z_]+:-(\d+)\}", r"\1", str(port)).split(":")[-2])
        return found

    main_ports = set(host_ports(main_compose))
    overlay_ports = host_ports(monitoring)
    assert not main_ports & set(overlay_ports)
    assert len(overlay_ports) == len(set(overlay_ports))


def test_grafana_has_no_anonymous_access_and_no_default_password(monitoring) -> None:
    env = monitoring["services"]["grafana"]["environment"]
    assert env["GF_AUTH_ANONYMOUS_ENABLED"] == "false"
    assert env["GF_USERS_ALLOW_SIGN_UP"] == "false"
    # `:?` makes compose refuse to start without it, instead of falling back to admin/admin.
    assert "${GRAFANA_ADMIN_PASSWORD:?" in env["GF_SECURITY_ADMIN_PASSWORD"]


def test_config_mounts_are_read_only(monitoring) -> None:
    for name in ("prometheus", "alertmanager", "grafana", "blackbox"):
        for volume in monitoring["services"][name]["volumes"]:
            if volume.startswith("./"):
                assert volume.endswith(":ro"), f"{name}: {volume}"


def test_cadvisor_is_unprivileged_and_mounts_the_host_read_only(monitoring) -> None:
    service = monitoring["services"]["cadvisor"]
    assert not service.get("privileged")
    assert not service.get("devices")
    assert all(volume.endswith(":ro") for volume in service["volumes"])
    assert "--docker_only=true" in service["command"]


def test_postgres_exporter_connects_with_the_same_database_settings_as_the_api(
    main_compose, monitoring
) -> None:
    env = monitoring["services"]["postgres-exporter"]["environment"]
    api_env = main_compose["x-api-environment"]
    assert env["DATA_SOURCE_URI"].startswith("postgres:5432/")
    assert "${POSTGRES_PASSWORD:?" in env["DATA_SOURCE_PASS"]
    assert env["DATA_SOURCE_USER"] == api_env["POSTGRES_USER"]
    assert env["DATA_SOURCE_URI"].split("/", 1)[1].split("?")[0] == api_env["POSTGRES_DB"]


def test_redis_exporter_targets_the_compose_redis_service(main_compose, monitoring) -> None:
    assert (
        monitoring["services"]["redis-exporter"]["environment"]["REDIS_ADDR"]
        == (main_compose["x-api-environment"]["REDIS_URL"].rsplit("/", 1)[0])
    )


def test_the_state_redis_exporter_targets_the_state_redis_service(main_compose, monitoring) -> None:
    assert (
        monitoring["services"]["redis-state-exporter"]["environment"]["REDIS_ADDR"]
        == (main_compose["x-api-environment"]["REDIS_STATE_URL"].rsplit("/", 1)[0])
    )


def test_both_redis_instances_are_scraped_and_told_apart_by_role(prometheus) -> None:
    redis_job = next(job for job in prometheus["scrape_configs"] if job["job_name"] == "redis")
    roles = {
        target: config["labels"]["role"]
        for config in redis_job["static_configs"]
        for target in config["targets"]
    }
    assert roles == {"redis-exporter:9121": "cache", "redis-state-exporter:9121": "state"}


def test_the_redis_alerts_that_depend_on_the_role_only_look_at_the_budget_redis(rules) -> None:
    for name in ("RedisEvictingKeys", "RedisMemoryNearLimit"):
        expr = next(rule for rule in rules if rule["alert"] == name)["expr"]
        assert 'role="state"' in expr and 'role="cache"' not in expr, name


def test_every_required_variable_is_documented_in_env_example() -> None:
    # A `${VAR:?...}` variable stops compose from starting; .env.example must say so.
    required = set(re.findall(r"\$\{([A-Z_]+):\?", MONITORING_COMPOSE.read_text()))
    assert required == {"GRAFANA_ADMIN_PASSWORD", "POSTGRES_PASSWORD"}
    documented = (ROOT / ".env.example").read_text()
    for name in required:
        assert re.search(rf"^{name}=", documented, re.MULTILINE), name


def test_prometheus_data_and_retention_are_bounded(monitoring) -> None:
    command = " ".join(monitoring["services"]["prometheus"]["command"])
    assert "--storage.tsdb.retention.time=" in command
    assert "--storage.tsdb.retention.size=" in command
    assert {"prometheus_data", "grafana_data"} <= set(monitoring["volumes"])


# ── prometheus.yml ───────────────────────────────────────────────────────────


def _jobs(prometheus: dict) -> dict[str, dict]:
    return {job["job_name"]: job for job in prometheus["scrape_configs"]}


def test_gateway_target_matches_the_apisix_exporter_settings(prometheus) -> None:
    export = _load(APISIX_CONFIG)["plugin_attr"]["prometheus"]
    job = _jobs(prometheus)["apisix"]
    assert job["static_configs"][0]["targets"] == [f"apisix:{export['export_addr']['port']}"]
    # export_uri is left at the plugin default; if it is ever set, the job must follow.
    assert job["metrics_path"] == export.get("export_uri", "/apisix/prometheus/metrics")


def test_replicas_are_scraped_directly_by_their_compose_names(main_compose, prometheus) -> None:
    job = _jobs(prometheus)["api"]
    port = main_compose["x-api-service"]["expose"][0]
    assert job["metrics_path"] == "/metrics"
    scraped = {config["labels"]["replica"]: config["targets"] for config in job["static_configs"]}
    assert scraped == {name: [f"{name}:{port}"] for name in ("api", "api-2")}
    for name in scraped:
        assert name in main_compose["services"]
        assert main_compose["services"][name]["environment"]["API_INSTANCE_NAME"] == name


def test_every_scrape_target_is_a_compose_service(main_compose, monitoring, prometheus) -> None:
    known = set(main_compose["services"]) | set(monitoring["services"])
    for name, job in _jobs(prometheus).items():
        if name == "prometheus":
            continue  # scrapes itself
        for config in job["static_configs"]:
            for target in config["targets"]:
                host = target.split("://")[-1].split(":")[0].split("/")[0]
                assert host in known | {"host.docker.internal"}, f"{name}: {target}"


def test_probe_jobs_relabel_to_the_blackbox_exporter(prometheus) -> None:
    job = _jobs(prometheus)["blackbox-http"]
    assert job["metrics_path"] == "/probe"
    assert {"service": "mlflow"} in [c["labels"] for c in job["static_configs"]]
    assert {"service": "ollama"} in [c["labels"] for c in job["static_configs"]]
    assert {"target_label": "__address__", "replacement": "blackbox:9115"} in job["relabel_configs"]


def test_rule_files_resolve_to_the_mounted_directory(monitoring, prometheus) -> None:
    mount = next(v for v in monitoring["services"]["prometheus"]["volumes"] if "rules" in v)
    container_dir = mount.split(":")[1]
    assert all(pattern.startswith(container_dir + "/") for pattern in prometheus["rule_files"])
    assert ALERT_RULES.parent == DOCKER / mount.split(":")[0].removeprefix("./")


def test_grafana_datasource_interval_matches_the_scrape_interval(prometheus) -> None:
    datasource = _load(DATASOURCE_YML)["datasources"][0]
    assert datasource["jsonData"]["timeInterval"] == prometheus["global"]["scrape_interval"]


# ── alert rules ──────────────────────────────────────────────────────────────


def test_alert_names_are_unique_and_every_alert_is_fully_described(rules) -> None:
    names = [rule["alert"] for rule in rules]
    assert len(names) == len(set(names))
    for rule in rules:
        assert rule["labels"]["severity"] in {"critical", "warning", "info"}, rule["alert"]
        assert rule["labels"]["layer"], rule["alert"]
        for field in ("summary", "description", "runbook"):
            assert rule["annotations"][field].strip(), f"{rule['alert']}: {field}"


def test_every_alert_is_covered_by_a_unit_test_and_documented(rules) -> None:
    tested = {
        case["alertname"]
        for group in _load(ALERT_TESTS)["tests"]
        for case in group.get("alert_rule_test", [])
    }
    doc = MONITORING_DOC.read_text()
    for rule in rules:
        assert rule["alert"] in tested, f"{rule['alert']} has no promtool unit test"
        assert rule["alert"] in doc, f"{rule['alert']} is missing from docs/monitoring.md"


def test_alert_runbook_links_point_at_a_real_heading() -> None:
    assert re.search(r"^## Alert reference$", MONITORING_DOC.read_text(), re.MULTILINE)


def test_alerts_only_name_gateway_routes_that_exist(rules) -> None:
    route_ids = {route["id"] for route in _load(APISIX_YAML)["routes"]}
    for rule in rules:
        if "apisix_" not in rule["expr"]:
            continue  # the API's own http_* series name application paths, not gateway route ids
        for alternation in re.findall(r'route=~"([^"]+)"', rule["expr"]):
            for route in alternation.split("|"):
                assert route in route_ids, f"{rule['alert']}: unknown gateway route {route!r}"


def test_the_llm_latency_alert_fires_before_the_gateway_cuts_requests_off(rules) -> None:
    routes = {route["id"]: route for route in _load(APISIX_YAML)["routes"]}
    rule = next(r for r in rules if r["alert"] == "GatewayLlmRoutesNearTimeout")
    threshold_ms = float(re.search(r"\)\s*>\s*(\d+)", rule["expr"]).group(1))
    for route_id in ("chat-stream", "llm-blocking"):
        assert threshold_ms < routes[route_id]["timeout"]["read"] * 1000, route_id


def test_rules_only_use_metrics_that_the_exporters_provide(rules) -> None:
    for rule in rules:
        for name in _metric_names(rule["expr"]):
            assert _known_metric(name), f"{rule['alert']}: unknown metric {name}"


# ── grafana ──────────────────────────────────────────────────────────────────


def test_provisioned_dashboard_directory_matches_the_mounts(monitoring) -> None:
    provider = _load(PROVIDER_YML)["providers"][0]
    mounts = monitoring["services"]["grafana"]["volumes"]
    assert f"./grafana/dashboards:{provider['options']['path']}:ro" in mounts
    assert "./grafana/provisioning:/etc/grafana/provisioning:ro" in mounts
    home = monitoring["services"]["grafana"]["environment"][
        "GF_DASHBOARDS_DEFAULT_HOME_DASHBOARD_PATH"
    ]
    assert home.startswith(provider["options"]["path"] + "/")
    assert (DASHBOARD_DIR / home.rsplit("/", 1)[1]).exists()


def test_there_are_five_dashboards_with_unique_uids(dashboards) -> None:
    assert list(dashboards) == [
        "00-overview.json",
        "10-gateway.json",
        "20-api-replicas.json",
        "30-dependencies.json",
        "40-jobs.json",
    ]
    uids = [d["uid"] for d in dashboards.values()]
    assert len(uids) == len(set(uids))
    assert all(0 < len(uid) <= 40 for uid in uids)
    assert all("ai-platform" in d["tags"] for d in dashboards.values())


def test_every_panel_queries_the_provisioned_datasource(dashboards) -> None:
    uid = _load(DATASOURCE_YML)["datasources"][0]["uid"]
    for name, dashboard in dashboards.items():
        for panel in _panels(dashboard):
            assert panel["datasource"]["uid"] == uid, (name, panel["title"])
            assert panel["targets"], (name, panel["title"])
            for target in panel["targets"]:
                assert target["datasource"]["uid"] == uid, (name, panel["title"])
                assert target["expr"].strip(), (name, panel["title"])
        for variable in dashboard["templating"]["list"]:
            assert variable["datasource"]["uid"] == uid, (name, variable["name"])


def test_every_panel_explains_how_to_read_it(dashboards) -> None:
    for name, dashboard in dashboards.items():
        for panel in _panels(dashboard):
            assert panel["description"].strip(), (name, panel["title"])


def test_panels_have_unique_ids_and_never_overlap(dashboards) -> None:
    for name, dashboard in dashboards.items():
        ids = [p["id"] for p in dashboard["panels"]]
        assert len(ids) == len(set(ids)), name
        boxes = [(p["title"], p["gridPos"]) for p in dashboard["panels"]]
        for title, pos in boxes:
            assert pos["x"] >= 0 and pos["x"] + pos["w"] <= 24, (name, title)
        for i, (title_a, a) in enumerate(boxes):
            for title_b, b in boxes[i + 1 :]:
                separate = (
                    a["x"] + a["w"] <= b["x"]
                    or b["x"] + b["w"] <= a["x"]
                    or a["y"] + a["h"] <= b["y"]
                    or b["y"] + b["h"] <= a["y"]
                )
                assert separate, f"{name}: '{title_a}' overlaps '{title_b}'"


def test_dashboards_only_use_metrics_that_the_exporters_provide(dashboards) -> None:
    for name, dashboard in dashboards.items():
        for expr in _expressions(dashboard):
            for metric in _metric_names(expr):
                assert _known_metric(metric), f"{name}: unknown metric {metric} in {expr}"


def test_dashboards_use_the_variable_they_declare(dashboards) -> None:
    for name, dashboard in dashboards.items():
        declared = {v["name"] for v in dashboard["templating"]["list"]}
        used = set()
        for expr in _expressions(dashboard):
            used |= {m for m in re.findall(r"\$(\w+)", expr) if not m.startswith("__")}
        assert used <= declared, f"{name}: undeclared variables {used - declared}"
        assert declared <= used, f"{name}: variables declared but never used {declared - used}"


def test_every_gateway_panel_that_slices_by_route_offers_the_route_selector(dashboards) -> None:
    gateway = dashboards["10-gateway.json"]
    assert [v["name"] for v in gateway["templating"]["list"]] == ["route"]
    assert [v["name"] for v in dashboards["20-api-replicas.json"]["templating"]["list"]] == [
        "replica"
    ]
    assert [v["name"] for v in dashboards["40-jobs.json"]["templating"]["list"]] == ["lane"]


# ── Alertmanager ─────────────────────────────────────────────────────────────

ALERTMANAGER_YML = DOCKER / "alertmanager" / "alertmanager.yml"


def test_prometheus_sends_alerts_to_the_alertmanager_service(monitoring, prometheus) -> None:
    targets = [
        target
        for manager in prometheus["alerting"]["alertmanagers"]
        for config in manager["static_configs"]
        for target in config["targets"]
    ]
    assert targets == ["alertmanager:9093"]
    assert "alertmanager" in monitoring["services"]


def test_alertmanager_is_scraped_so_that_its_absence_is_noticed(prometheus) -> None:
    assert "alertmanager" in _jobs(prometheus)
    # ScrapeTargetDown covers every job except the gateway and replicas, so this one is covered.
    rule = next(
        r for r in _load(ALERT_RULES)["groups"][0]["rules"] if r["alert"] == "ScrapeTargetDown"
    )
    assert "alertmanager" not in rule["expr"]


def test_every_route_and_inhibit_rule_names_a_receiver_and_labels_that_exist(rules) -> None:
    config = _load(ALERTMANAGER_YML)
    receivers = {receiver["name"] for receiver in config["receivers"]}

    def routes(route):
        yield route
        for child in route.get("routes", []):
            yield from routes(child)

    for route in routes(config["route"]):
        assert route["receiver"] in receivers
    # grouping and inhibition rely on the labels every alert is required to carry
    assert set(config["route"]["group_by"]) <= {"alertname", "layer", "severity"}
    for rule in config["inhibit_rules"]:
        for label in rule.get("equal", []):
            assert all(label in alert["labels"] for alert in rules), label


def test_the_inhibit_rule_that_names_alerts_names_real_ones(rules) -> None:
    config = _load(ALERTMANAGER_YML)
    names = {rule["alert"] for rule in rules}
    for inhibit in config["inhibit_rules"]:
        for matcher in inhibit.get("source_matchers", []) + inhibit.get("target_matchers", []):
            if matcher.startswith("alertname"):
                mentioned = set(re.findall(r"[A-Z][A-Za-z]+", matcher.split("=", 1)[1]))
                assert mentioned <= names, matcher


def test_the_budget_alert_covers_exactly_the_budgeted_routes(rules) -> None:
    from ai_engineer_lab.api.middleware import RATE_LIMITED_PATHS

    rule = next(r for r in rules if r["alert"] == "DailyTokenBudgetExhausted")
    named = set(re.search(r'route=~"([^"]+)"', rule["expr"]).group(1).split("|"))
    assert named == set(RATE_LIMITED_PATHS)


def test_alert_email_never_holds_the_password_in_the_repository() -> None:
    config = _load(ALERTMANAGER_YML)
    emails = [e for r in config["receivers"] for e in r.get("email_configs", [])]

    assert not emails, "the public template must not send to a personal recipient"
    for email in emails:
        assert "auth_password" not in email and "auth_secret" not in email  # no inline secret
        assert email["auth_password_file"] == "/etc/alertmanager/smtp_password"
        assert email["require_tls"] is True
        assert email["smarthost"].endswith(":587")  # submission port, upgraded with STARTTLS


def test_the_smtp_password_file_is_mounted_read_only_and_has_a_safe_default(monitoring) -> None:
    mount = next(
        v
        for v in monitoring["services"]["alertmanager"]["volumes"]
        if v.endswith(":/etc/alertmanager/smtp_password:ro")
    )

    assert "${ALERTMANAGER_SMTP_PASSWORD_FILE:-" in mount  # optional: the stack starts without it
    placeholder = DOCKER / "alertmanager" / "smtp_password.empty"
    assert placeholder.exists() and placeholder.read_text() == ""  # the default holds no secret


def test_the_smtp_password_variable_is_documented() -> None:
    assert "ALERTMANAGER_SMTP_PASSWORD_FILE" in (ROOT / ".env.example").read_text()
