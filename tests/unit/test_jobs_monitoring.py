"""The monitoring of background jobs stays tied to the things it monitors.

``test_monitoring_config.py`` checks the whole monitoring stack in general (every rule is unit-tested and
documented, every metric exists). These are the couplings specific to the jobs: a threshold that only makes
sense next to a number in the code, a service name written in a rule and in Compose, a port in two places.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.jobs.lanes import ALL_LANES, DEAD_QUEUE, Lane, queue_name
from ai_engineer_lab.jobs.repository import JobRepository
from ai_engineer_lab.messaging import metrics as job_metrics
from ai_engineer_lab.messaging import worker
from ai_engineer_lab.messaging.topology import WORK_POLICY

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
DOCKER = ROOT / "docker"
MESSAGING = DOCKER / "docker-compose.messaging.yml"
MESSAGING_MONITORING = DOCKER / "docker-compose.messaging-monitoring.yml"
MONITORING = DOCKER / "docker-compose.monitoring.yml"
PROMETHEUS = DOCKER / "prometheus" / "prometheus.yml"
SCRAPE = DOCKER / "prometheus" / "scrape.d" / "messaging.yml"
RULES = DOCKER / "prometheus" / "rules" / "alerts.yml"
DASHBOARD = DOCKER / "grafana" / "dashboards" / "40-jobs.json"
DOC = ROOT / "docs" / "monitoring.md"


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text())


@pytest.fixture(scope="module")
def scrape_jobs() -> dict[str, dict]:
    return {job["job_name"]: job for job in load(SCRAPE)["scrape_configs"]}


@pytest.fixture(scope="module")
def messaging() -> dict:
    return load(MESSAGING)


@pytest.fixture(scope="module")
def job_alerts() -> dict[str, dict]:
    group = next(g for g in load(RULES)["groups"] if g["name"] == "jobs")
    return {rule["alert"]: rule for rule in group["rules"]}


def worker_services(compose: dict) -> list[str]:
    return sorted(
        name for name, service in compose["services"].items() if name.startswith("worker-")
    )


def metrics_port(compose: dict, service: str) -> int:
    return int(compose["services"][service]["environment"]["METRICS_PORT"])


# ── where the metrics come from ──────────────────────────────────────────────


def test_the_jobs_scrape_file_reaches_prometheus_only_through_the_overlay_that_mounts_it(
    messaging,
) -> None:
    mounts = load(MESSAGING_MONITORING)["services"]["prometheus"]["volumes"]
    assert mounts == [
        "./prometheus/scrape.d/messaging.yml:/etc/prometheus/scrape.d/messaging.yml:ro"
    ]
    patterns = load(PROMETHEUS)["scrape_config_files"]
    assert all(p.startswith("/etc/prometheus/scrape.d/") for p in patterns)
    # the monitoring overlay on its own must not pull the file in: its targets would then show as down
    assert not any("scrape.d" in v for v in load(MONITORING)["services"]["prometheus"]["volumes"])
    assert SCRAPE.is_file()


def test_the_broker_is_scraped_at_the_plugins_port_by_a_fixed_address(
    scrape_jobs, messaging
) -> None:
    plugins = (DOCKER / "rabbitmq" / "enabled_plugins").read_text()
    assert "rabbitmq_prometheus" in plugins and "rabbitmq" in messaging["services"]
    for name in ("rabbitmq", "rabbitmq-queues"):
        (config,) = scrape_jobs[name]["static_configs"]
        assert config["targets"] == ["rabbitmq:15692"], "static: a dead broker must read as up == 0"
    assert scrape_jobs["rabbitmq"]["metrics_path"] == "/metrics"
    queues = scrape_jobs["rabbitmq-queues"]
    assert queues["metrics_path"] == "/metrics/detailed"
    assert set(queues["params"]["family"]) == {"queue_coarse_metrics", "queue_metrics"}


def test_the_relay_and_the_workers_are_found_by_dns_on_the_ports_they_serve(
    scrape_jobs, messaging
) -> None:
    (relay_dns,) = scrape_jobs["job-relay"]["dns_sd_configs"]
    assert relay_dns["names"] == ["job-relay"]
    assert relay_dns["port"] == metrics_port(messaging, "job-relay")

    (workers_dns,) = scrape_jobs["job-workers"]["dns_sd_configs"]
    assert sorted(workers_dns["names"]) == worker_services(messaging)
    assert {metrics_port(messaging, name) for name in workers_dns["names"]} == {workers_dns["port"]}
    for name in ("job-relay", "job-workers"):
        assert "dns_sd_configs" in scrape_jobs[name] and "static_configs" not in scrape_jobs[name]


def test_the_ports_in_compose_are_the_ones_the_processes_actually_default_to(messaging) -> None:
    import inspect

    from ai_engineer_lab.messaging import relay

    assert 'getenv("METRICS_PORT", "9465")' in inspect.getsource(relay.main)
    assert 'getenv("METRICS_PORT", "9464")' in inspect.getsource(worker.main)
    assert metrics_port(messaging, "job-relay") == 9465
    assert {metrics_port(messaging, s) for s in worker_services(messaging)} == {9464}


def test_scrape_job_names_do_not_collide_with_the_core_ones(scrape_jobs) -> None:
    core = {job["job_name"] for job in load(PROMETHEUS)["scrape_configs"]}
    assert not core & set(scrape_jobs)


# ── alerts and what they refer to ────────────────────────────────────────────


def test_alerts_select_scrape_jobs_that_exist(job_alerts, scrape_jobs) -> None:
    named = {
        job for rule in job_alerts.values() for job in re.findall(r'job="([^"]+)"', rule["expr"])
    }
    assert named and named <= set(scrape_jobs)


def test_every_jobs_alert_is_in_the_jobs_layer_and_the_urgent_ones_are_critical(job_alerts) -> None:
    assert {rule["labels"]["layer"] for rule in job_alerts.values()} == {"jobs"}
    critical = {n for n, r in job_alerts.items() if r["labels"]["severity"] == "critical"}
    assert critical == {
        "JobRelayMissing",
        "JobsWaitingWithNoWorker",
        "OutboxStalled",
        "WorkerEventLoopStalled",
        "RabbitMqDown",
        "RabbitMqAlarm",
    }


def test_the_missing_worker_alert_names_exactly_the_worker_services_in_compose(
    job_alerts, messaging
) -> None:
    named = re.findall(r'"service", "([^"]+)"', job_alerts["JobWorkerServiceMissing"]["expr"])
    assert sorted(named) == worker_services(messaging)


def test_alerts_that_notice_something_missing_only_fire_where_the_overlay_runs(job_alerts) -> None:
    gate = 'on() (count(up{job="rabbitmq"}) > 0)'
    for name in ("JobRelayMissing", "JobWorkerServiceMissing"):
        assert gate in job_alerts[name]["expr"], name


def test_lane_names_in_the_alerts_are_the_real_lanes(job_alerts) -> None:
    sla = job_alerts["JobQueueWaitSlaBreached"]["expr"]
    assert set(re.findall(r'lane="([^"]+)"', sla)) == {lane.value for lane in Lane}
    backlog = job_alerts["JobQueueBacklog"]["expr"]
    assert 'lane!="eval.judge"' in backlog, "a long evaluation queue is normal, not a backlog"
    assert {Lane.EVAL_JUDGE.value} == {lane.value for lane in ALL_LANES if "eval" in lane.value}


def test_the_wait_targets_in_the_text_are_the_ones_in_the_expression(job_alerts) -> None:
    rule = job_alerts["JobQueueWaitSlaBreached"]
    thresholds = [float(t) for t in re.findall(r"\)\s*>\s*(\d+)\s*\n", rule["expr"])]
    assert thresholds == [5, 60, 900]
    text = rule["annotations"]["description"]
    assert (
        "5 s (ingest.fast)" in text
        and "60 s (ingest.bulk)" in text
        and "15 minutes (ai_engineer_lab.evaluation.judge)" in text
    )


def test_the_dead_letter_queue_alert_watches_the_dead_letter_queue(job_alerts) -> None:
    assert f'queue="{DEAD_QUEUE}"' in job_alerts["DeadLetterQueueNotDrained"]["expr"]


def test_the_near_full_alert_matches_the_work_queues_not_the_dead_letter_queue(job_alerts) -> None:
    expr = job_alerts["JobQueueNearFull"]["expr"]
    pattern = (
        re.search(r'queue=~"([^"]+)"', expr).group(1).replace("\\\\", "\\")
    )  # PromQL unescapes
    for lane in ALL_LANES:
        assert re.fullmatch(pattern, queue_name(lane)), queue_name(lane)
    assert not re.fullmatch(pattern, DEAD_QUEUE)
    threshold = float(re.search(r">\s*(\d+)\s*$", expr.strip()).group(1))
    limit = WORK_POLICY["max-length"]
    assert limit / 2 <= threshold < limit, "warn well before the broker starts refusing messages"
    assert str(limit) in job_alerts["JobQueueNearFull"]["annotations"]["summary"]


# ── thresholds that only make sense next to a number in the code ─────────────


def test_the_outbox_alert_waits_longer_than_any_ordinary_retry_delay(job_alerts) -> None:
    threshold = float(
        re.search(r">\s*(\d+)\s*$", job_alerts["OutboxStalled"]["expr"].strip()).group(1)
    )
    cap = Settings.model_fields["jobs_retry_cap_seconds"].default
    assert threshold >= 2 * cap, "a job waiting out its longest retry delay must not look stuck"


def test_the_stalled_worker_alert_fires_before_the_worker_ends_itself(job_alerts) -> None:
    import inspect

    threshold = float(
        re.search(r">\s*(\d+)\s*$", job_alerts["WorkerEventLoopStalled"]["expr"].strip()).group(1)
    )
    watchdog = inspect.signature(worker.Worker.__init__).parameters["watchdog_seconds"].default
    assert threshold < watchdog
    assert (
        f"{int(watchdog)} seconds"
        in job_alerts["WorkerEventLoopStalled"]["annotations"]["description"]
    )


def test_the_stalled_job_alert_and_the_statistic_agree_on_what_stalled_means() -> None:
    import inspect

    default = inspect.signature(JobRepository.stats).parameters["stall_seconds"].default
    assert default == 300.0
    rules = {r["alert"]: r for g in load(RULES)["groups"] for r in g["rules"]}
    assert "five minutes" in rules["JobsStalled"]["annotations"]["summary"]


# ── the dashboard ────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def dashboard() -> dict:
    return json.loads(DASHBOARD.read_text())


def panel(dashboard: dict, title: str) -> dict:
    return next(p for p in dashboard["panels"] if p.get("title") == title)


def threshold_steps(p: dict) -> list[float]:
    return [
        s["value"]
        for s in p["fieldConfig"]["defaults"]["thresholds"]["steps"]
        if s["value"] is not None
    ]


def test_the_dashboard_marks_the_same_limits_the_alerts_use(dashboard, job_alerts) -> None:
    assert 600 in threshold_steps(panel(dashboard, "Oldest unconfirmed message"))
    assert "> 600" in job_alerts["OutboxStalled"]["expr"]
    assert 8000 in threshold_steps(panel(dashboard, "Messages waiting in the broker"))
    assert "> 8000" in job_alerts["JobQueueNearFull"]["expr"]


def test_count_tiles_read_zero_not_no_data_when_there_is_nothing_to_count(dashboard) -> None:
    """The relay exports ``jobs_in_state`` only for states that have rows, and a counter that never moved has no
    increase to report. On a healthy idle system these tiles must say 0, not "No data" (which looks like broken
    monitoring). Found by the live drill: "Unfinished jobs" was empty on an idle stack."""
    for title in ("Unfinished jobs", "Failed jobs kept for replay", "Dead letters, last 15 min"):
        (target,) = panel(dashboard, title)["targets"]
        assert target["expr"].endswith(" or vector(0)"), title


def test_the_workers_up_tile_still_reads_zero_when_every_worker_is_down(dashboard) -> None:
    """``count(up == 1)`` returns nothing when all workers are down, which is exactly when it must say 0."""
    (target,) = panel(dashboard, "Workers up")["targets"]
    assert target["expr"] == 'sum(up{job="job-workers"})'


def test_the_lane_selector_lists_the_lanes_the_database_reports(dashboard) -> None:
    (variable,) = dashboard["templating"]["list"]
    assert variable["definition"] == "label_values(jobs_in_state, lane)"
    assert variable["includeAll"] and variable["multi"]


def test_every_metric_the_jobs_services_export_is_used_by_an_alert_or_a_panel(
    dashboard, job_alerts
) -> None:
    used = " ".join(
        [r["expr"] for r in job_alerts.values()]
        + [t["expr"] for p in dashboard["panels"] for t in p.get("targets", [])]
    )
    exported = {
        family.name for family in job_metrics.REGISTRY.collect()
    }  # counters without their _total suffix
    unused = sorted(name for name in exported if name not in used.replace("_total", ""))
    assert unused == [], f"exported but never alerted on or shown: {unused}"


def test_the_dashboard_is_in_the_same_folder_and_style_as_the_others(dashboard) -> None:
    assert dashboard["uid"] == "ai-jobs" and "ai-platform" in dashboard["tags"]
    assert dashboard["description"].strip().endswith("overlay is running.")


# ── documentation ────────────────────────────────────────────────────────────


def test_the_docs_give_the_four_file_command_and_every_jobs_alert(job_alerts) -> None:
    text = DOC.read_text()
    assert "docker-compose.messaging-monitoring.yml" in text
    for name in job_alerts:
        assert name in text, f"{name} is missing from docs/monitoring.md"
