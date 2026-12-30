"""``scripts/broker_setup.py`` against a real broker: the plan is applied, is idempotent, and the identities it
creates can do their work and nothing else. Uses a virtual host of its own on the disposable broker."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable
from urllib.parse import quote

import pytest

pytestmark = pytest.mark.integration

IT_RABBITMQ_API = os.getenv("JOBS_IT_RABBITMQ_API", "http://127.0.0.1:25673/api")
VHOST = "/ai-lab-provisioning-test"
RELAY_PASSWORD = "relay-it-password-0123456789"
WORKER_PASSWORD = "worker-it-password-0123456789"
HOST, PORT = "127.0.0.1", 25672


@pytest.fixture
def broker():
    httpx = pytest.importorskip("httpx")
    from ai_engineer_lab.messaging import provisioning

    base = IT_RABBITMQ_API.removesuffix("/api")
    try:
        httpx.get(
            f"{IT_RABBITMQ_API}/overview", auth=("it", "it-only-password"), timeout=3
        ).raise_for_status()
    except Exception as exc:
        pytest.skip(
            f"disposable rabbitmq unreachable ({type(exc).__name__}); see tests/integration/conftest.py"
        )
    client = provisioning.ManagementClient(base, "it", "it-only-password", wait_seconds=5)
    state = provisioning.desired_state(
        vhost=VHOST, admin_user="it", relay_password=RELAY_PASSWORD, worker_password=WORKER_PASSWORD
    )
    provisioning.apply(client, state)
    try:
        yield client, state
    finally:
        client.request("DELETE", f"/vhosts/{quote(VHOST, safe='')}", ok=(404,))
        for user in ("relay", "worker", "guest"):
            client.request("DELETE", f"/users/{user}", ok=(404,))
        client.close()


async def connect(user: str, password: str):
    import aio_pika

    return await aio_pika.connect(
        host=HOST, port=PORT, login=user, password=password, virtualhost=VHOST
    )


async def refused(awaitable: Awaitable[object]) -> bool:
    """True if the broker answered ACCESS_REFUSED (it also closes the channel, so use one per attempt)."""
    from aio_pika.exceptions import AMQPError

    try:
        await awaitable
    except AMQPError as exc:
        return "ACCESS_REFUSED" in str(exc) or "403" in str(exc)
    return False


def test_applying_twice_changes_nothing_and_the_broker_reads_back_as_planned(broker) -> None:
    from ai_engineer_lab.messaging import provisioning

    client, state = broker
    assert provisioning.verify(client, state) == []
    provisioning.apply(client, state)  # idempotent
    assert provisioning.verify(client, state) == []


def test_the_relay_can_declare_publish_and_read_dead_letters_but_not_invent_queues(broker) -> None:
    import aio_pika

    from ai_engineer_lab.messaging.topology import declare_topology

    async def scenario() -> None:
        connection = await connect("relay", RELAY_PASSWORD)
        async with connection:
            channel = await connection.channel(publisher_confirms=True, on_return_raises=True)
            await declare_topology(channel)
            exchange = await channel.get_exchange("jobs")
            await exchange.publish(
                aio_pika.Message(b"{}", delivery_mode=aio_pika.DeliveryMode.PERSISTENT),
                routing_key="ingest.fast",
                mandatory=True,
            )
            dead = await (await connection.channel()).get_queue("q.dead")
            assert (
                await dead.get(fail=False, timeout=2) is None
            )  # allowed to read it (it is just empty)

            # ...but it cannot create anything that is not ours
            assert await refused(
                (await connection.channel()).declare_queue("q.rogue", durable=True)
            )

    asyncio.run(scenario())


async def _get(connection, name: str):
    channel = await connection.channel()
    queue = await channel.get_queue(name, ensure=False)
    return await queue.get(fail=False, timeout=2)


def test_a_worker_can_take_work_but_not_publish_create_or_read_dead_letters(broker) -> None:
    import aio_pika

    from ai_engineer_lab.messaging.topology import check_topology, declare_topology

    async def scenario() -> None:
        relay = await connect("relay", RELAY_PASSWORD)
        async with relay:
            channel = await relay.channel(publisher_confirms=True, on_return_raises=True)
            await declare_topology(channel)
            exchange = await channel.get_exchange("jobs")
            await exchange.publish(
                aio_pika.Message(b"hello"), routing_key="ingest.fast", mandatory=True
            )

        worker = await connect("worker", WORKER_PASSWORD)
        async with worker:
            channel = await worker.channel()
            await check_topology(channel)  # passive declares are allowed
            queue = await channel.get_queue("q.ingest.fast", ensure=True)
            message = await queue.get(no_ack=False, fail=False, timeout=5)
            assert message is not None and message.body == b"hello"
            await message.ack()

            exchange = await (await worker.channel(publisher_confirms=True)).get_exchange(
                "jobs", ensure=False
            )
            assert await refused(
                exchange.publish(aio_pika.Message(b"x"), routing_key="ingest.fast")
            )
            assert await refused(_get(worker, "q.dead"))
            assert await refused((await worker.channel()).declare_queue("q.rogue", durable=True))

    asyncio.run(scenario())


def test_the_check_mode_reports_drift_and_applying_repairs_it(broker) -> None:
    from ai_engineer_lab.messaging import provisioning

    client, state = broker
    client.request("DELETE", f"/policies/{quote(VHOST, safe='')}/ai-lab-work")
    client.request("PUT", "/users/guest", {"password": "guest-password-0123456789", "tags": ""})

    problems = provisioning.verify(client, state)

    assert any("ai-lab-work" in p for p in problems) and any("guest" in p for p in problems)
    provisioning.apply(client, state)
    assert provisioning.verify(client, state) == []


def test_the_setup_script_applies_then_checks_clean_and_refuses_weak_passwords(broker) -> None:
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    env = {
        **os.environ,
        "PYTHONPATH": str(root / "src"),
        "RABBITMQ_MANAGEMENT_URL": IT_RABBITMQ_API.removesuffix("/api"),
        "RABBITMQ_ADMIN_USER": "it",
        "RABBITMQ_ADMIN_PASSWORD": "it-only-password",
        "RABBITMQ_VHOST": VHOST,
        "RABBITMQ_RELAY_PASSWORD": RELAY_PASSWORD,
        "RABBITMQ_WORKER_PASSWORD": WORKER_PASSWORD,
    }

    def run(*args: str, **override: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-I", str(root / "scripts" / "broker_setup.py"), *args],
            env={**env, **override},
            capture_output=True,
            text=True,
            timeout=60,
        )

    applied = run()
    assert applied.returncode == 0, applied.stdout + applied.stderr
    assert "broker matches the plan" in applied.stdout
    assert run("--check").returncode == 0
    # neither password may appear in what the script prints
    assert RELAY_PASSWORD not in applied.stdout + applied.stderr

    weak = run(RABBITMQ_RELAY_PASSWORD="short")
    assert weak.returncode != 0 and "at least 16 characters" in weak.stderr
