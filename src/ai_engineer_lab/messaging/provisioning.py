"""Provisioning of RabbitMQ itself: the virtual host, who may do what, and the operator-tunable policies.

Run by ``scripts/broker_setup.py`` (the ``broker-setup`` container in docker/docker-compose.messaging.yml).
Everything here is a ``PUT`` of a desired state, so running it again is harmless, and it is how a wiped or
replaced broker is brought back: run it, then start the relay (which redeclares the queues).

Three identities, each allowed only what it uses:

==========  ====================================================  ==========================================
user        needs                                                 so it gets
==========  ====================================================  ==========================================
``admin``   operating the broker (management UI)                  everything in this virtual host
``relay``   declares the topology, publishes to ``jobs``,         configure, write and read on our own
            consumes ``q.dead``                                   exchanges and queues, and nothing else
``worker``  takes messages from the work queues                   read on the work queues only
==========  ====================================================  ==========================================

The API never connects to the broker at all (it writes the outbox), so it has no identity here.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

import httpx

from ai_engineer_lab.jobs.lanes import (
    ALL_LANES,
    DEAD_LETTER_EXCHANGE,
    DEAD_QUEUE,
    JOBS_EXCHANGE,
    queue_name,
)
from ai_engineer_lab.messaging.topology import (
    DEAD_POLICY,
    DEAD_QUEUE_PATTERN,
    WORK_POLICY,
    WORK_QUEUE_PATTERN,
)

MIN_PASSWORD_LENGTH = 16
# Guards against a runaway client: a connection leak or a queue-per-request bug.
VHOST_LIMITS = {"max-connections": 64, "max-queues": 32}

NOTHING = "^$"  # matches only the empty string: no permission


def _names(*names: str) -> str:
    """One anchored regex that matches exactly these names."""
    return "^(" + "|".join(re.escape(name) for name in names) + ")$"


def work_queues() -> list[str]:
    return [queue_name(lane) for lane in ALL_LANES]


@dataclass(frozen=True)
class Permission:
    configure: str
    write: str
    read: str

    def as_body(self) -> dict[str, str]:
        return {"configure": self.configure, "write": self.write, "read": self.read}


def relay_permission() -> Permission:
    # Measured: declaring a queue that has a dead-letter exchange needs *read* on that queue as well (the broker
    # reads from it to dead-letter), so the relay, which declares the topology, can read what it declares.
    ours = _names(JOBS_EXCHANGE, DEAD_LETTER_EXCHANGE, DEAD_QUEUE, *work_queues())
    return Permission(configure=ours, write=ours, read=ours)


def worker_permission() -> Permission:
    return Permission(configure=NOTHING, write=NOTHING, read=_names(*work_queues()))


def admin_permission() -> Permission:
    return Permission(configure=".*", write=".*", read=".*")


@dataclass(frozen=True)
class DesiredState:
    vhost: str
    admin_user: str
    # name -> (password, tags, permission). The admin's password is not ours to set: it exists already.
    users: dict[str, tuple[str, str, Permission]]
    policies: dict[str, dict[str, Any]] = field(default_factory=dict)
    limits: dict[str, int] = field(default_factory=lambda: dict(VHOST_LIMITS))


def desired_state(
    *, vhost: str, admin_user: str, relay_password: str, worker_password: str
) -> DesiredState:
    for who, password in (("relay", relay_password), ("worker", worker_password)):
        if len(password) < MIN_PASSWORD_LENGTH:
            raise ValueError(
                f"the {who} password must be at least {MIN_PASSWORD_LENGTH} characters "
                "(openssl rand -hex 24 makes a good one)"
            )
    if relay_password == worker_password:
        raise ValueError(
            "the relay and worker passwords must differ: they have different privileges"
        )
    return DesiredState(
        vhost=vhost,
        admin_user=admin_user,
        users={
            "relay": (relay_password, "", relay_permission()),
            "worker": (worker_password, "", worker_permission()),
        },
        policies={
            "ai-lab-work": {
                "pattern": WORK_QUEUE_PATTERN,
                "apply-to": "queues",
                "definition": dict(WORK_POLICY),
                "priority": 0,
            },
            "ai-lab-dead": {
                "pattern": DEAD_QUEUE_PATTERN,
                "apply-to": "queues",
                "definition": dict(DEAD_POLICY),
                "priority": 0,
            },
        },
    )


class ManagementClient:
    """The few management-API calls provisioning needs, with a retry while the plugin is still starting."""

    def __init__(
        self,
        base_url: str,
        user: str,
        password: str,
        *,
        wait_seconds: float = 90.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._http = httpx.Client(
            base_url=base_url.rstrip("/") + "/api",
            auth=(user, password),
            timeout=10,
            transport=transport,
        )
        self._wait_seconds = wait_seconds

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> ManagementClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        ok: tuple[int, ...] = (),
    ) -> httpx.Response:
        deadline = time.monotonic() + self._wait_seconds
        delay = 1.0
        while True:
            try:
                response = self._http.request(method, path, json=body)
            except httpx.TransportError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(delay)
                delay = min(delay * 2, 10.0)
                continue
            if response.status_code in (502, 503) and time.monotonic() < deadline:
                time.sleep(delay)
                delay = min(delay * 2, 10.0)
                continue
            if response.status_code >= 400 and response.status_code not in ok:
                raise ProvisioningError(
                    f"{method} {path} -> {response.status_code}: {response.text[:300]}"
                )
            return response


class ProvisioningError(RuntimeError):
    pass


def _v(vhost: str) -> str:
    return quote(vhost, safe="")


def apply(client: ManagementClient, state: DesiredState) -> list[str]:
    """Make the broker match ``state``. Returns what was done, for the log."""
    done: list[str] = []
    vhost = _v(state.vhost)
    client.request(
        "PUT",
        f"/vhosts/{vhost}",
        {
            "description": "ai-engineer-lab async jobs",
            "default_queue_type": "quorum",
            "tags": "ai-lab",
        },
    )
    done.append(f"vhost {state.vhost} (default queue type quorum)")
    client.request(
        "PUT",
        f"/permissions/{vhost}/{quote(state.admin_user, safe='')}",
        admin_permission().as_body(),
    )
    done.append(f"admin {state.admin_user}: full access to {state.vhost}")
    for name, (password, tags, permission) in state.users.items():
        client.request("PUT", f"/users/{name}", {"password": password, "tags": tags})
        client.request("PUT", f"/permissions/{vhost}/{name}", permission.as_body())
        done.append(f"user {name}: least-privilege permissions on {state.vhost}")
    for name, policy in state.policies.items():
        client.request("PUT", f"/policies/{vhost}/{name}", policy)
        done.append(f"policy {name}: {policy['definition']}")
    for limit, value in state.limits.items():
        client.request("PUT", f"/vhost-limits/{vhost}/{limit}", {"value": value})
    done.append(f"vhost limits {state.limits}")
    if client.request("DELETE", "/users/guest", ok=(404,)).status_code != 404:
        done.append("removed the default guest user")
    return done


def verify(client: ManagementClient, state: DesiredState) -> list[str]:
    """Read the broker back and describe every difference from ``state`` (empty means it matches)."""
    problems: list[str] = []
    vhost = _v(state.vhost)
    found = client.request("GET", f"/vhosts/{vhost}", ok=(404,))
    if found.status_code == 404:
        return [f"virtual host {state.vhost} does not exist"]
    if found.json().get("default_queue_type") != "quorum":
        problems.append("the virtual host's default queue type is not quorum")
    for name, (_, _, permission) in {
        **state.users,
        state.admin_user: ("", "", admin_permission()),
    }.items():
        got = client.request("GET", f"/permissions/{vhost}/{quote(name, safe='')}", ok=(404,))
        if got.status_code == 404:
            problems.append(f"{name} has no permissions on {state.vhost}")
        elif {k: got.json().get(k) for k in ("configure", "write", "read")} != permission.as_body():
            problems.append(f"{name}'s permissions differ from the intended ones")
    for name, policy in state.policies.items():
        got = client.request("GET", f"/policies/{vhost}/{name}", ok=(404,))
        if got.status_code == 404:
            problems.append(f"policy {name} is missing")
        elif (
            got.json().get("definition") != policy["definition"]
            or got.json().get("pattern") != policy["pattern"]
        ):
            problems.append(f"policy {name} differs from the intended one")
    limits = client.request("GET", f"/vhost-limits/{vhost}").json()
    actual = limits[0]["value"] if limits else {}
    if actual != state.limits:
        problems.append(f"vhost limits are {actual}, expected {state.limits}")
    if client.request("GET", "/users/guest", ok=(404,)).status_code != 404:
        problems.append("the default guest user still exists")
    return problems
