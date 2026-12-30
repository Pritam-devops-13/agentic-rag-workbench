"""The monitoring of the jobs services, run for real: a throwaway Prometheus with the project's own configuration,
rules and scrape file, attached to the chaos project's network, looking at the real containers.

``promtool`` (tests/unit) proves each alert's *logic* on synthetic series. This proves the rest: that the scrape
file finds the real targets (the relay and workers by DNS, the broker at its plugin port), that every series the
rules and the dashboard name exists, that every dashboard query is valid PromQL against real data, and that when
something is actually broken the right alert fires, and clears when it is repaired.

It does not send an email and does not render Grafana; both are listed as not validated in docs/async_jobs.md.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path

import httpx
import pytest
import yaml

pytestmark = pytest.mark.chaos

ROOT = Path(__file__).resolve().parents[2]
PROMETHEUS_IMAGE = "prom/prometheus:v3.15.0"
PORT = 29090
NAME = "ai-lab-chaos-prometheus"


@pytest.fixture(scope="module")
def prometheus(stack):
    """The real prometheus.yml, rules and scrape file (mounted as the overlay mounts them) on the chaos network."""
    subprocess.run(["docker", "rm", "-f", NAME], capture_output=True)
    docker = ROOT / "docker" / "prometheus"
    # Scrape every 3 s so that the drill takes minutes, not an hour; everything else is untouched.
    config = (
        (docker / "prometheus.yml")
        .read_text()
        .replace("scrape_interval: 15s", "scrape_interval: 3s")
        .replace(
            "scrape_timeout: 10s", "scrape_timeout: 3s"
        )  # Prometheus rejects a timeout above the interval
    )
    config = config.replace("evaluation_interval: 15s", "evaluation_interval: 3s")
    assert "scrape_interval: 3s" in config and "scrape_timeout: 3s" in config, (
        "prometheus.yml changed shape"
    )
    conf_dir = Path(stack.env.get("TMPDIR", "/tmp")) / "chaos-prometheus"
    conf_dir.mkdir(exist_ok=True)
    (conf_dir / "prometheus.yml").write_text(config)
    run = subprocess.run(
        [
            "docker", "run", "-d", "--name", NAME, "--network", "ai-lab-chaos_default",
            "-p", f"127.0.0.1:{PORT}:9090",
            "-v", f"{conf_dir / 'prometheus.yml'}:/etc/prometheus/prometheus.yml:ro",
            "-v", f"{docker / 'rules'}:/etc/prometheus/rules:ro",
            "-v", f"{docker / 'scrape.d' / 'messaging.yml'}:/etc/prometheus/scrape.d/messaging.yml:ro",
            PROMETHEUS_IMAGE,
        ],
        capture_output=True,
        text=True,
    )  # fmt: skip
    assert run.returncode == 0, run.stderr
    base = f"http://127.0.0.1:{PORT}"
    try:
        stack.wait_until(lambda: _ok(f"{base}/-/ready"), timeout=60, what="Prometheus to be ready")
    except AssertionError:
        logs = subprocess.run(["docker", "logs", NAME], capture_output=True, text=True)
        subprocess.run(["docker", "rm", "-f", NAME], capture_output=True)
        raise AssertionError(
            f"Prometheus did not start:\n{logs.stdout}{logs.stderr}"[-2000:]
        ) from None
    yield base
    subprocess.run(["docker", "rm", "-f", NAME], capture_output=True)


def _ok(url: str) -> bool:
    try:
        return httpx.get(url, timeout=3).status_code == 200
    except httpx.HTTPError:
        return False


def query(base: str, expr: str) -> list[dict]:
    response = httpx.get(f"{base}/api/v1/query", params={"query": expr}, timeout=15).json()
    assert response["status"] == "success", (expr, response)
    return response["data"]["result"]


def firing(base: str) -> set[str]:
    alerts = httpx.get(f"{base}/api/v1/alerts", timeout=15).json()["data"]["alerts"]
    return {a["labels"]["alertname"] for a in alerts if a["state"] == "firing"}


def test_the_real_scrape_file_finds_the_broker_the_relay_and_every_worker_service(
    stack, prometheus, healthy
) -> None:
    def found():
        targets = httpx.get(f"{prometheus}/api/v1/targets", timeout=15).json()["data"][
            "activeTargets"
        ]
        up = {
            (t["labels"]["job"], t["labels"].get("service", ""))
            for t in targets
            if t["health"] == "up"
        }
        needed = {
            ("rabbitmq", ""),
            ("rabbitmq-queues", ""),
            ("job-relay", "job-relay"),
            ("job-workers", "worker-interactive"),
            ("job-workers", "worker-batch"),
            ("job-workers", "worker-eval"),
        }
        return up if needed <= up else None

    stack.wait_until(found, timeout=90, what="every jobs scrape target to be up")


def test_the_series_the_rules_and_dashboard_name_exist_on_the_real_stack(
    stack, prometheus, healthy
) -> None:
    # Give the stack something to report: a few finished jobs, so counters and histograms have samples.
    jobs = [stack.create("test.sleep", seconds=1) for _ in range(6)]
    stack.wait_terminal([j.job_id for j in jobs], timeout=120)
    time.sleep(10)  # a few scrapes

    names = {
        "jobs_processed_total", "job_duration_seconds_count", "job_queue_wait_seconds_count", "jobs_in_state",
        "worker_slots_busy", "worker_last_loop_timestamp_seconds", "outbox_pending", "outbox_oldest_age_seconds",
        "jobs_stalled", "relay_published_total", "rabbitmq_connections", "rabbitmq_detailed_queue_messages_ready",
        "rabbitmq_alarms_memory_used_watermark", "rabbitmq_alarms_free_disk_space_watermark",
    }  # fmt: skip
    missing = sorted(n for n in names if not query(prometheus, n))
    assert missing == [], f"not present in Prometheus: {missing}"

    by_queue = {
        r["metric"]["queue"] for r in query(prometheus, "rabbitmq_detailed_queue_messages_ready")
    }
    assert {"q.ingest.fast", "q.ingest.bulk", "q.eval.judge", "q.dead"} <= by_queue
    lanes = {r["metric"]["lane"] for r in query(prometheus, "jobs_in_state")}
    assert "ingest.fast" in lanes, (
        "the database-derived gauges come from the relay holding the reconciler lock"
    )


def test_every_dashboard_query_is_valid_and_most_have_data(stack, prometheus, healthy) -> None:
    dashboard = json.loads((ROOT / "docker/grafana/dashboards/40-jobs.json").read_text())
    empty, total = [], 0
    for panel in dashboard["panels"]:
        for target in panel.get("targets", []):
            expr = target["expr"].replace("$__rate_interval", "1m").replace("$lane", ".+")
            total += 1
            if not query(prometheus, expr):
                empty.append(panel["title"])
    assert total >= 20
    # Panels about failure (dead letters, retries, publish failures, recoveries, alarms) are empty on a healthy
    # stack; the ones that describe normal operation must have data.
    must_have_data = {"Unfinished jobs", "Failed jobs kept for replay", "Dead letters, last 15 min",
                      "Job relays up", "Workers up", "Jobs by state", "Worker slots busy",
                      "Messages waiting in the broker", "RabbitMQ", "Memory alarm", "Disk alarm"}  # fmt: skip
    assert not must_have_data & set(empty), (
        f"panels with no data that should have some: {must_have_data & set(empty)}"
    )


def test_no_jobs_alert_fires_on_a_healthy_stack(stack, prometheus, healthy) -> None:
    time.sleep(15)
    assert {
        a
        for a in firing(prometheus)
        if a.startswith(("Job", "Rabbit", "Outbox", "Relay", "Worker", "Dead"))
    } == set()


def test_breaking_the_relay_a_worker_service_and_the_broker_fires_the_right_alerts_and_repair_clears_them(
    stack, prometheus, healthy
) -> None:
    stack.compose("stop", "job-relay", "worker-batch")
    stack.rabbitmqctl("set_vm_memory_high_watermark", "0.0001")
    expected = {"JobRelayMissing", "JobWorkerServiceMissing", "RabbitMqAlarm"}
    try:
        stack.wait_until(
            lambda: expected <= firing(prometheus),
            timeout=300,
            interval=5,
            what=f"{sorted(expected)} to fire",
        )
        alerts = httpx.get(f"{prometheus}/api/v1/alerts", timeout=15).json()["data"]["alerts"]
        named = {
            a["labels"].get("service")
            for a in alerts
            if a["labels"]["alertname"] == "JobWorkerServiceMissing"
        }
        assert named == {"worker-batch"}, "only the stopped service is named"
        assert "RabbitMqDown" not in firing(prometheus), "the broker is still answering"
    finally:
        stack.rabbitmqctl("set_vm_memory_high_watermark", "0.6")
        stack.compose("start", "job-relay", "worker-batch")
    stack.wait_healthy("job-relay", "worker-batch")
    stack.wait_until(
        lambda: not (expected & firing(prometheus)),
        timeout=240,
        interval=5,
        what="the alerts to clear after repair",
    )
    assert not re.search("Missing|Alarm", " ".join(firing(prometheus)))


def test_the_rule_file_loaded_without_errors_and_every_rule_group_evaluates(
    stack, prometheus, healthy
) -> None:
    groups = httpx.get(f"{prometheus}/api/v1/rules", timeout=15).json()["data"]["groups"]
    jobs = next(g for g in groups if g["name"] == "jobs")
    assert len(jobs["rules"]) == len(
        next(
            g
            for g in yaml.safe_load((ROOT / "docker/prometheus/rules/alerts.yml").read_text())[
                "groups"
            ]
            if g["name"] == "jobs"
        )["rules"]
    )
    assert all(r["health"] == "ok" for g in groups for r in g["rules"]), [
        (r["name"], r.get("lastError")) for g in groups for r in g["rules"] if r["health"] != "ok"
    ]
