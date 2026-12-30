"""The broker series that the alert rules and the dashboard name must exist on a real RabbitMQ.

The rules are unit-tested with synthetic series (promtool), which proves their logic but not that the metric names
are real. This scrapes the disposable broker the way Prometheus does and checks every ``rabbitmq_*`` name used in
``docker/prometheus/rules/alerts.yml`` and ``docker/grafana/dashboards/40-jobs.json``, and the labels they select by.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from pathlib import Path

import httpx
import pytest
import yaml

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
METRICS = os.getenv("JOBS_IT_RABBITMQ_METRICS", "http://127.0.0.1:25692")
AMQP = {"host": "127.0.0.1", "port": 25672, "login": "it", "password": "it-only-password"}


def referenced_names() -> set[str]:
    rules = yaml.safe_load((ROOT / "docker/prometheus/rules/alerts.yml").read_text())
    expressions = [r["expr"] for g in rules["groups"] for r in g["rules"]]
    dashboard = json.loads((ROOT / "docker/grafana/dashboards/40-jobs.json").read_text())
    expressions += [t["expr"] for p in dashboard["panels"] for t in p.get("targets", [])]
    return {name for expr in expressions for name in re.findall(r"\brabbitmq_[a-z_]+", expr)}


@pytest.fixture
def broker_with_topology(clean_broker):
    """The queues the application declares, with one message waiting, so that per-queue series exist."""
    import aio_pika

    from ai_engineer_lab.messaging.topology import declare_topology

    async def prepare() -> None:
        connection = await aio_pika.connect(**AMQP)
        async with connection:
            channel = await connection.channel(publisher_confirms=True)
            await declare_topology(channel)
            exchange = await channel.get_exchange("jobs")
            await exchange.publish(
                aio_pika.Message(b"{}"), routing_key="ingest.fast", mandatory=True
            )

    try:
        httpx.get(f"{METRICS}/metrics", timeout=3).raise_for_status()
    except Exception as exc:
        pytest.skip(
            f"the broker's metrics port is not reachable ({type(exc).__name__}); see conftest.py"
        )
    asyncio.run(prepare())
    return METRICS


def scrape(base: str, path: str, **params) -> str:
    # The plugin refreshes per-queue figures on the broker's collection interval, so allow a moment.
    for _ in range(20):
        response = httpx.get(f"{base}{path}", params=params, timeout=10)
        response.raise_for_status()
        if "q.ingest.fast" in response.text or "queue" not in path:
            return response.text
        asyncio.run(asyncio.sleep(0.5))
    return response.text


def test_every_broker_metric_the_rules_and_dashboard_use_is_exported(broker_with_topology) -> None:
    node = scrape(broker_with_topology, "/metrics")
    queues = scrape(
        broker_with_topology,
        "/metrics/detailed",
        family=["queue_coarse_metrics", "queue_metrics"],
    )
    exported = set(re.findall(r"^(rabbitmq_[a-z_]+)", node + queues, re.MULTILINE))

    missing = sorted(referenced_names() - exported)

    assert referenced_names(), "the check would be vacuous"
    assert missing == [], f"named in a rule or panel but not exported by RabbitMQ: {missing}"


def ready_by_queue(base: str) -> tuple[dict[str, float], list[str]]:
    text = scrape(base, "/metrics/detailed", family=["queue_coarse_metrics", "queue_metrics"])
    ready = re.findall(
        r"^rabbitmq_detailed_queue_messages_ready\{([^}]*)\}\s+(\S+)", text, re.MULTILINE
    )
    return {
        re.search(r'queue="([^"]+)"', labels).group(1): float(value) for labels, value in ready
    }, [labels for labels, _ in ready]


def test_the_per_queue_series_carry_the_labels_the_alerts_select_by(broker_with_topology) -> None:
    # The broker refreshes per-queue figures on an interval, so the published message shows up a moment later.
    deadline = time.monotonic() + 30
    by_queue, labels = ready_by_queue(broker_with_topology)
    while by_queue.get("q.ingest.fast") != 1.0 and time.monotonic() < deadline:
        time.sleep(1)
        by_queue, labels = ready_by_queue(broker_with_topology)

    assert {"q.ingest.fast", "q.ingest.bulk", "q.eval.judge", "q.dead"} <= set(by_queue)
    assert by_queue["q.ingest.fast"] == 1.0 and by_queue["q.dead"] == 0.0
    assert all('vhost="' in label for label in labels)


def test_the_two_alarm_gauges_start_clear(broker_with_topology) -> None:
    node = scrape(broker_with_topology, "/metrics")

    for name in (
        "rabbitmq_alarms_memory_used_watermark",
        "rabbitmq_alarms_free_disk_space_watermark",
    ):
        values = re.findall(rf"^{name}(?:\{{[^}}]*\}})?\s+(\S+)", node, re.MULTILINE)
        assert values and set(values) == {"0"}, name
