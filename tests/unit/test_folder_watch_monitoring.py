"""The inbox watcher's monitoring stays tied to the things it monitors.

``test_monitoring_config.py`` checks every rule is unit-tested and documented. These are the couplings specific
to the watcher: its port in Compose, in the scrape file and in the code; the metric names in the rules; the
overlay that keeps the watcher from being reported down on a stack that does not run it.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from ai_engineer_lab.ingestion_watcher import metrics
from ai_engineer_lab.ingestion_watcher import watcher as watcher_module

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
DOCKER = ROOT / "docker"
WATCHER_COMPOSE = DOCKER / "docker-compose.folder-watch.yml"
OVERLAY = DOCKER / "docker-compose.folder-watch-monitoring.yml"
MONITORING = DOCKER / "docker-compose.monitoring.yml"
MESSAGING_OVERLAY = DOCKER / "docker-compose.messaging-monitoring.yml"
PROMETHEUS = DOCKER / "prometheus" / "prometheus.yml"
SCRAPE_DIR = DOCKER / "prometheus" / "scrape.d"
SCRAPE = SCRAPE_DIR / "folder-watch.yml"
RULES = DOCKER / "prometheus" / "rules" / "alerts.yml"
DOC = ROOT / "docs" / "monitoring.md"


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text())


@pytest.fixture(scope="module")
def alerts() -> dict[str, dict]:
    group = next(g for g in load(RULES)["groups"] if g["name"] == "folder-watch")
    return {rule["alert"]: rule for rule in group["rules"]}


def test_the_scrape_file_reaches_prometheus_only_through_the_overlay_that_mounts_it() -> None:
    mounts = load(OVERLAY)["services"]["prometheus"]["volumes"]
    assert mounts == [
        "./prometheus/scrape.d/folder-watch.yml:/etc/prometheus/scrape.d/folder-watch.yml:ro"
    ]
    # neither the monitoring overlay nor the messaging one may pull it in: the target would show as down
    for other in (MONITORING, MESSAGING_OVERLAY):
        assert not any(
            "folder-watch" in v for v in load(other)["services"]["prometheus"]["volumes"]
        )
    assert SCRAPE.is_file()
    assert "/etc/prometheus/scrape.d/*.yml" in load(PROMETHEUS)["scrape_config_files"]


def test_the_watcher_is_scraped_at_a_fixed_address_on_the_port_compose_and_the_code_use() -> None:
    (job,) = load(SCRAPE)["scrape_configs"]
    assert job["job_name"] == "folder-watcher"
    # fixed, not DNS: a stopped watcher must read `up == 0` so ScrapeTargetDown names it
    assert "dns_sd_configs" not in job
    (target,) = job["static_configs"][0]["targets"]
    service = load(WATCHER_COMPOSE)["services"]["folder-watcher"]
    host, port = target.split(":")
    assert host == "folder-watcher"
    assert int(port) == int(service["environment"]["METRICS_PORT"])
    assert 'os.getenv("METRICS_PORT", "9466")' in Path(watcher_module.__file__).read_text()
    assert port == "9466"


def test_the_scrape_job_name_does_not_collide_with_another_file() -> None:
    names = [
        job["job_name"]
        for path in [PROMETHEUS, *SCRAPE_DIR.glob("*.yml")]
        for job in load(path).get("scrape_configs", [])
    ]
    assert len(names) == len(set(names))


def test_scrape_target_down_covers_the_watcher() -> None:
    rule = next(
        r for g in load(RULES)["groups"] for r in g["rules"] if r["alert"] == "ScrapeTargetDown"
    )
    excluded = re.search(r'job!~"([^"]+)"', rule["expr"]).group(1)
    # PromQL anchors the regex, so fullmatch is the same test
    assert not re.fullmatch(excluded, "folder-watcher"), "a dead watcher would have no alert"


def test_alerts_select_the_scrape_job_that_exists_and_only_exported_metrics(alerts) -> None:
    exported = {family.name for family in metrics.REGISTRY.collect()}
    for name, rule in alerts.items():
        for job in re.findall(r'job="([^"]+)"', rule["expr"]):
            assert job == "folder-watcher", name
        for used in re.findall(r"\bfolder_watch_[a-z_]+", rule["expr"]):
            assert used.removesuffix("_total") in exported, f"{name}: {used} is not exported"


def test_every_metric_the_watcher_exports_is_used_by_an_alert(alerts) -> None:
    used = " ".join(rule["expr"] for rule in alerts.values()).replace("_total", "")
    unused = sorted(f.name for f in metrics.REGISTRY.collect() if f.name not in used)
    assert unused == [], f"exported but never alerted on: {unused}"


def test_every_outcome_the_watcher_counts_starts_at_zero() -> None:
    # increase() of a labelled counter that first appears at 1 is empty, so the first rejected file would not alert
    seen = {
        sample.labels["outcome"]: sample.value
        for family in metrics.REGISTRY.collect()
        if family.name == "folder_watch_files"
        for sample in family.samples
        if sample.name == "folder_watch_files_total"
    }
    assert set(seen) == set(metrics.OUTCOMES)
    assert set(seen.values()) == {0.0}


def test_the_outcomes_the_code_counts_are_the_ones_declared() -> None:
    source = Path(watcher_module.__file__).read_text()
    counted = set(re.findall(r'_metrics\.inc\("([a-z]+)"\)', source))
    assert counted == set(metrics.OUTCOMES)


def test_the_rejected_alert_watches_the_outcome_the_code_calls_rejected(alerts) -> None:
    assert 'outcome="rejected"' in alerts["FolderWatcherRejectedFile"]["expr"]
    assert "rejected" in metrics.OUTCOMES


def test_the_stalled_alert_waits_longer_than_the_watchers_own_idle_check(alerts) -> None:
    threshold = float(
        re.search(r">\s*(\d+)\s*$", alerts["FolderWatcherStalled"]["expr"].strip()).group(1)
    )
    assert (
        threshold > watcher_module.WATCHDOG_SECONDS
    )  # the container is unhealthy first, then Prometheus pages


def test_the_alerts_are_in_the_jobs_layer_and_none_is_critical(alerts) -> None:
    assert {r["labels"]["layer"] for r in alerts.values()} == {"jobs"}
    assert {r["labels"]["severity"] for r in alerts.values()} <= {"warning", "info"}


def test_the_docs_give_the_overlay_and_every_watcher_alert(alerts) -> None:
    text = DOC.read_text()
    assert "-f docker/docker-compose.folder-watch-monitoring.yml --env-file .env up -d" in text
    for name in alerts:
        assert name in text, f"{name} is missing from docs/monitoring.md"
