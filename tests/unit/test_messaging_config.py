"""Static guards for the async-jobs overlay (docker/docker-compose.messaging.yml) and the broker provisioning.

Like the monitoring guards these cannot prove the stack runs; they pin what is easy to break silently: a
password with a default, a published broker port, a worker pointed at a queue that does not exist, a compose
default that drifted from the application's own. ``tests/integration/test_broker_provisioning.py`` runs the same
provisioning against a real broker.
"""

from __future__ import annotations

import importlib.util
import inspect
import json
import os
import re
from pathlib import Path

import httpx
import pytest
import yaml

from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.jobs.lanes import ALL_LANES, DEAD_QUEUE, JOBS_EXCHANGE, queue_name
from ai_engineer_lab.messaging import provisioning, relay, worker
from ai_engineer_lab.messaging.topology import (
    DEAD_POLICY,
    DEAD_QUEUE_PATTERN,
    WORK_POLICY,
    WORK_QUEUE_PATTERN,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
DOCKER = ROOT / "docker"
MESSAGING = DOCKER / "docker-compose.messaging.yml"
MAIN = DOCKER / "docker-compose.mlflow.yml"
MONITORING = DOCKER / "docker-compose.monitoring.yml"
IT_STACK = ROOT / "tests" / "integration" / "jobs_stack" / "docker-compose.yml"

PASSWORDS = {"RABBITMQ_ADMIN_PASSWORD", "RABBITMQ_RELAY_PASSWORD", "RABBITMQ_WORKER_PASSWORD"}
APP_SERVICES = ["job-relay", "worker-interactive", "worker-batch", "worker-eval"]
WORKERS = APP_SERVICES[1:]
API_REPLICAS = ["api", "api-2"]
# Read straight from the environment (by the entry points, or by MLflow itself), not through Settings.
NOT_SETTINGS = {
    "METRICS_PORT",
    "MLFLOW_ENABLE_ASYNC_TRACE_LOGGING",
    "RELAY_HEALTH_FILE",
    "WORKER_HEALTH_FILE",
}


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text())


@pytest.fixture(scope="module")
def overlay() -> dict:
    return _load(MESSAGING)


def _env(service: dict) -> dict[str, str]:
    return {k: str(v) for k, v in service["environment"].items()}


# ── the overlay ──────────────────────────────────────────────────────────────


def test_overlay_adds_the_expected_services_and_switches_the_api_replicas_on(overlay) -> None:
    assert set(overlay["services"]) == {"rabbitmq", "broker-setup", *APP_SERVICES, *API_REPLICAS}
    main = _load(MAIN)["services"]
    assert all(name in main for name in API_REPLICAS), "the overlay only amends replicas that exist"
    for name in API_REPLICAS:
        service = overlay["services"][name]
        assert set(service) == {"environment"}, "an amendment, not a redefinition"
        assert _env(service)["JOBS_ENABLED"] == "true"


def test_the_api_replicas_get_job_settings_but_no_broker_credentials(overlay) -> None:
    for name in API_REPLICAS:
        env = _env(overlay["services"][name])
        assert all(key.startswith("JOBS_") for key in env)
        assert not any("RABBITMQ" in key or "RABBITMQ" in value for key, value in env.items())
    assert overlay["services"]["api"]["environment"] == overlay["services"]["api-2"]["environment"]


def test_the_broker_image_is_pinned_and_is_the_one_the_tests_run_against(overlay) -> None:
    image = overlay["services"]["rabbitmq"]["image"]
    assert re.fullmatch(r"rabbitmq:\d+\.\d+\.\d+-management", image), image
    assert image == _load(IT_STACK)["services"]["rabbitmq"]["image"], (
        "the disposable stack the integration and chaos tests use must run the broker version that ships"
    )


def test_services_built_from_the_api_image_never_try_to_pull_it(overlay) -> None:
    for name in ("broker-setup", *APP_SERVICES):
        service = overlay["services"][name]
        assert (
            service["image"] == "${JOBS_IMAGE:-ai-engineer-api-local:${API_IMAGE_TAG:-latest}}"
        ), name
        assert service["pull_policy"] == "never", name


def test_only_the_management_ui_is_published_and_only_on_loopback(overlay) -> None:
    for name, service in overlay["services"].items():
        ports = [str(p) for p in service.get("ports", [])]
        if name == "rabbitmq":
            assert (
                len(ports) == 1
                and ports[0].startswith("127.0.0.1:")
                and ports[0].endswith(":15672")
            )
        else:
            assert not ports, f"{name} must not publish a port"
    text = MESSAGING.read_text()
    # AMQP and the metrics endpoint are reached on the Compose network, never from the host.
    assert not re.search(r'^\s*-\s*"[^"]*:(5672|15692)"', text, re.MULTILINE)


def test_overlay_host_ports_do_not_collide_with_the_other_stacks(overlay) -> None:
    def host_ports(compose: dict) -> list[str]:
        return [
            re.sub(r"\$\{[A-Z_]+:-(\d+)\}", r"\1", str(port)).split(":")[-2]
            for service in compose["services"].values()
            for port in service.get("ports", [])
        ]

    others = set(host_ports(_load(MAIN))) | set(host_ports(_load(MONITORING)))
    mine = host_ports(overlay)
    assert mine and not others & set(mine)


def test_every_password_is_required_with_no_default_and_is_documented() -> None:
    text = MESSAGING.read_text()
    required = set(re.findall(r"\$\{([A-Z_]+):\?", text))
    assert required == PASSWORDS | {"POSTGRES_PASSWORD"}
    for name in PASSWORDS:
        assert f"${{{name}:-" not in text, f"{name} must never have a default"
    documented = (ROOT / ".env.example").read_text()
    for name in PASSWORDS:
        assert re.search(rf"^{name}=\s*$", documented, re.MULTILINE), f"{name} must be listed empty"


def test_each_service_receives_only_the_credentials_it_needs(overlay) -> None:
    services = overlay["services"]
    relay_env, setup_env = _env(services["job-relay"]), _env(services["broker-setup"])
    assert relay_env["RABBITMQ_USER"] == "relay"
    assert "RABBITMQ_RELAY_PASSWORD" in relay_env["RABBITMQ_PASSWORD"]
    for name in WORKERS:
        env = _env(services[name])
        assert env["RABBITMQ_USER"] == "worker"
        assert "RABBITMQ_WORKER_PASSWORD" in env["RABBITMQ_PASSWORD"]
        assert "ADMIN" not in " ".join(env.values()) and "RELAY" not in " ".join(env.values())
    assert "ADMIN" not in " ".join(relay_env.values()) and "WORKER" not in " ".join(
        relay_env.values()
    )
    assert all(p in " ".join(setup_env.values()) for p in PASSWORDS)


def test_broker_data_lives_on_a_named_volume_under_a_fixed_node_name(overlay) -> None:
    service = overlay["services"]["rabbitmq"]
    assert service["hostname"] == "rabbitmq"  # the node name names the data directory
    assert "rabbitmq_data:/var/lib/rabbitmq" in service["volumes"]
    assert "rabbitmq_data" in overlay["volumes"]


def test_config_mounts_are_read_only(overlay) -> None:
    for volume in overlay["services"]["rabbitmq"]["volumes"]:
        if volume.startswith("./"):
            assert volume.endswith(":ro"), volume


def test_the_relay_and_workers_replace_the_images_http_healthcheck_with_their_heartbeat_file(
    overlay,
) -> None:
    for name in APP_SERVICES:
        probe = " ".join(overlay["services"][name]["healthcheck"]["test"])
        assert "8001" not in probe and "urllib.request" not in probe, f"{name} serves no HTTP"
    assert str(worker.HEALTH_FILE) in " ".join(
        overlay["services"]["worker-eval"]["healthcheck"]["test"]
    )
    assert str(relay.HEALTH_FILE) in " ".join(
        overlay["services"]["job-relay"]["healthcheck"]["test"]
    )
    assert overlay["services"]["broker-setup"]["healthcheck"] == {"disable": True}


def test_containers_get_longer_to_stop_than_a_worker_needs_to_hand_its_jobs_back(overlay) -> None:
    grace = inspect.signature(worker.Worker.__init__).parameters["shutdown_grace"].default
    for name in WORKERS:
        seconds = int(overlay["services"][name]["stop_grace_period"].rstrip("s"))
        assert seconds > grace, (
            f"{name}: Docker would kill the worker while it is still handing jobs back"
        )


def test_nothing_runs_privileged_and_every_app_container_drops_its_capabilities(overlay) -> None:
    for name, service in overlay["services"].items():
        assert not service.get("privileged"), name
    for name in ("broker-setup", *APP_SERVICES):
        service = overlay["services"][name]
        assert service["cap_drop"] == ["ALL"], name
        assert "no-new-privileges:true" in service["security_opt"], name


def test_every_long_running_container_has_a_memory_limit(overlay) -> None:
    for name in ("rabbitmq", *APP_SERVICES):
        assert overlay["services"][name].get("mem_limit"), name


def test_one_worker_service_per_lane_and_the_judge_lane_is_serial(overlay) -> None:
    def queues(name: str) -> list[str]:
        command = overlay["services"][name]["command"]
        return command[command.index("--queues") + 1].split(",")

    served = [q for name in WORKERS for q in queues(name)]
    assert sorted(served) == sorted(queue_name(lane) for lane in ALL_LANES)
    command = overlay["services"]["worker-eval"]["command"]
    assert queues("worker-eval") == ["q.eval.judge"]
    assert command[command.index("--concurrency") + 1] == str(worker.LANE_LIMITS["eval.judge"])


def test_commands_name_modules_and_scripts_that_exist(overlay) -> None:
    for name in APP_SERVICES:
        command = overlay["services"][name]["command"]
        assert command[:2] == ["python", "-m"]
        assert importlib.util.find_spec(command[2]) is not None, command[2]
    assert (ROOT / overlay["services"]["broker-setup"]["command"][1]).is_file()


def test_every_environment_variable_is_a_real_setting(overlay) -> None:
    fields = set(Settings.model_fields)
    for name in [*APP_SERVICES, *API_REPLICAS]:
        for variable in _env(overlay["services"][name]):
            assert variable.lower() in fields or variable in NOT_SETTINGS, (
                f"{name}: {variable} is not read by Settings, so setting it does nothing"
            )


def test_compose_defaults_equal_the_applications_own_defaults(overlay) -> None:
    """`${JOBS_LEASE_SECONDS:-60}` here and `jobs_lease_seconds = 60` there must not drift apart."""
    checked = 0
    for name in [*APP_SERVICES, *API_REPLICAS]:
        for variable, value in _env(overlay["services"][name]).items():
            match = re.fullmatch(r"\$\{[A-Z_]+:-([^}]*)\}", value)
            field = Settings.model_fields.get(variable.lower())
            if not match or field is None or field.is_required():
                continue
            if match.group(1) == "":
                continue  # blank is "not set": the application decides (LLM_MODEL and LLM_ENDPOINTS follow LLM_GATEWAY_ENDPOINTS)
            default = field.get_default(call_default_factory=True)
            if default is None:
                continue
            if isinstance(default, bool):
                assert match.group(1).lower() == str(default).lower(), f"{name}: {variable}"
            elif isinstance(default, int | float):
                assert float(match.group(1)) == float(default), f"{name}: {variable}"
            elif isinstance(default, list | dict):
                assert json.loads(match.group(1)) == default, f"{name}: {variable}"
            else:
                assert match.group(1) == str(default), f"{name}: {variable}"
            checked += 1
    assert checked >= 12, "the comparison silently stopped checking anything"


def _resolved(value: str, from_dotenv: dict[str, str]) -> str:
    """What Compose would put in the container for ``value`` if .env supplied ``from_dotenv``."""

    def substitute(match: re.Match[str]) -> str:
        name, default = match.group(1), match.group(2)
        return from_dotenv.get(name, default if default is not None else "x" * 24)

    return re.sub(r"\$\{([A-Z_]+)(?::[-?]([^}]*))?\}", substitute, value)


@pytest.mark.parametrize("service", [*APP_SERVICES, "broker-setup"])
def test_a_container_starts_with_the_settings_a_real_env_file_would_give_it(
    overlay, service, monkeypatch
) -> None:
    """The real .env has AUTH_ENABLED=true and a lot more. The services that run without WorkOS credentials
    must still be able to build their settings, or they crash on their first job. The settings are built from
    the container's environment, as they are in the container."""
    dotenv = {"AUTH_ENABLED": "true", "ENVIRONMENT": "local", "AUTH_COOKIE_SECURE": "true"}
    for key in [k for k in os.environ if k.lower() in Settings.model_fields]:
        monkeypatch.delenv(key)  # nothing of the developer's shell leaks in
    for key, value in _env(overlay["services"][service]).items():
        monkeypatch.setenv(key, _resolved(value, dotenv))

    settings = Settings(_env_file=None)  # raises if authentication would be demanded

    assert settings.auth_enabled is False, f"{service} must not run with authentication on"


def test_the_plugin_list_enables_management_and_prometheus_only() -> None:
    text = (DOCKER / "rabbitmq" / "enabled_plugins").read_text().strip()
    assert text.endswith(".")  # an Erlang term
    assert set(re.findall(r"rabbitmq_\w+", text)) == {"rabbitmq_management", "rabbitmq_prometheus"}


def test_the_broker_blocks_publishers_before_it_runs_out_of_memory_or_disk() -> None:
    config = dict(
        re.findall(
            r"^([\w.]+)\s*=\s*(\S+)", (DOCKER / "rabbitmq" / "rabbitmq.conf").read_text(), re.M
        )
    )
    assert 0.3 <= float(config["vm_memory_high_watermark.relative"]) <= 0.7
    assert config["disk_free_limit.absolute"].endswith("GB")


# ── the provisioning plan ────────────────────────────────────────────────────

RELAY_PW, WORKER_PW = "r" * 24, "w" * 24


def _permissions() -> dict[str, provisioning.Permission]:
    return {
        "relay": provisioning.relay_permission(),
        "worker": provisioning.worker_permission(),
    }


def _matches(pattern: str, name: str) -> bool:
    return re.search(pattern, name) is not None  # RabbitMQ matches permission regexes unanchored


def test_the_relay_may_use_exactly_our_exchanges_and_queues() -> None:
    relay_permission = provisioning.relay_permission()
    ours = [JOBS_EXCHANGE, "jobs.dlx", DEAD_QUEUE, *provisioning.work_queues()]
    for name in ours:
        assert _matches(relay_permission.configure, name) and _matches(relay_permission.write, name)
        assert _matches(relay_permission.read, name)
    for foreign in ("q.rogue", "jobs2", "xjobs", "q.ingest.fast.evil", "amq.topic", "mlflow", ""):
        assert not _matches(relay_permission.configure, foreign), foreign
        assert not _matches(relay_permission.write, foreign), foreign


def test_a_worker_can_only_read_the_work_queues() -> None:
    permission = provisioning.worker_permission()
    for name in provisioning.work_queues():
        assert _matches(permission.read, name)
    for denied in (DEAD_QUEUE, JOBS_EXCHANGE, "jobs.dlx", "q.ingest.fast.evil", "q.rogue"):
        assert not _matches(permission.read, denied), denied
    for name in ("jobs", "q.ingest.fast", "q.rogue", "anything"):
        assert not _matches(permission.configure, name) and not _matches(permission.write, name)


def test_the_policies_match_the_queues_they_are_meant_for_and_carry_the_topology_settings() -> None:
    state = provisioning.desired_state(
        vhost="/v", admin_user="admin", relay_password=RELAY_PW, worker_password=WORKER_PW
    )
    work, dead = state.policies["ai-lab-work"], state.policies["ai-lab-dead"]
    assert work["definition"] == WORK_POLICY and dead["definition"] == DEAD_POLICY
    for name in provisioning.work_queues():
        assert re.search(WORK_QUEUE_PATTERN, name) and not re.search(DEAD_QUEUE_PATTERN, name)
    assert re.search(DEAD_QUEUE_PATTERN, DEAD_QUEUE) and not re.search(
        WORK_QUEUE_PATTERN, DEAD_QUEUE
    )
    assert work["apply-to"] == dead["apply-to"] == "queues"


@pytest.mark.parametrize(
    ("relay_pw", "worker_pw", "message"),
    [
        ("short", WORKER_PW, "relay password must be at least 16"),
        (RELAY_PW, "short", "worker password must be at least 16"),
        (RELAY_PW, RELAY_PW, "must differ"),
    ],
)
def test_weak_or_shared_passwords_are_refused(relay_pw, worker_pw, message) -> None:
    with pytest.raises(ValueError, match=message):
        provisioning.desired_state(
            vhost="/v", admin_user="admin", relay_password=relay_pw, worker_password=worker_pw
        )


class FakeManagementApi:
    """The slice of the RabbitMQ management API that provisioning uses, kept in memory."""

    def __init__(self) -> None:
        self.vhosts: dict[str, dict] = {}
        self.users: dict[str, dict] = {"guest": {"tags": "administrator"}}
        self.permissions: dict[tuple[str, str], dict] = {}
        self.policies: dict[tuple[str, str], dict] = {}
        self.limits: dict[str, dict] = {}
        self.calls: list[tuple[str, str]] = []
        self.raw_paths: list[str] = []
        self.fail_next = 0

    def handle(self, request: httpx.Request) -> httpx.Response:
        import json
        from urllib.parse import unquote

        if self.fail_next:
            self.fail_next -= 1
            return httpx.Response(503, text="starting")
        raw = request.url.raw_path.decode().removeprefix("/api/")
        self.raw_paths.append(raw)
        parts = [
            unquote(part) for part in raw.split("/")
        ]  # split first: an encoded vhost "/x" is one segment
        path = "/".join(parts)
        body = json.loads(request.content) if request.content else {}
        self.calls.append((request.method, path))
        kind, rest = parts[0], parts[1:]
        store = {
            "vhosts": self.vhosts,
            "users": self.users,
            "permissions": self.permissions,
            "policies": self.policies,
        }
        if kind == "vhost-limits":
            vhost = rest[0]
            if request.method == "PUT":
                self.limits.setdefault(vhost, {})[rest[1]] = body["value"]
                return httpx.Response(204)
            return httpx.Response(
                200,
                json=[{"vhost": vhost, "value": self.limits[vhost]}]
                if vhost in self.limits
                else [],
            )
        key: str | tuple[str, str] = rest[0] if len(rest) == 1 else (rest[0], rest[1])
        table = store[kind]
        if request.method == "PUT":
            table[key] = body
            return httpx.Response(201)
        if request.method == "DELETE":
            return httpx.Response(204) if table.pop(key, None) is not None else httpx.Response(404)
        return httpx.Response(200, json=table[key]) if key in table else httpx.Response(404)


@pytest.fixture
def fake() -> FakeManagementApi:
    return FakeManagementApi()


def _client(fake: FakeManagementApi, wait: float = 0.0) -> provisioning.ManagementClient:
    return provisioning.ManagementClient(
        "http://rabbitmq:15672",
        "admin",
        "pw",
        wait_seconds=wait,
        transport=httpx.MockTransport(fake.handle),
    )


def _state() -> provisioning.DesiredState:
    return provisioning.desired_state(
        vhost="/ai-lab", admin_user="admin", relay_password=RELAY_PW, worker_password=WORKER_PW
    )


def test_apply_creates_everything_and_removes_guest_and_verify_agrees(fake) -> None:
    client = _client(fake)

    done = provisioning.apply(client, _state())

    assert "/ai-lab" in fake.vhosts and fake.vhosts["/ai-lab"]["default_queue_type"] == "quorum"
    assert {"relay", "worker"} <= set(fake.users) and "guest" not in fake.users
    assert fake.permissions[("/ai-lab", "worker")] == provisioning.worker_permission().as_body()
    assert fake.permissions[("/ai-lab", "admin")] == provisioning.admin_permission().as_body()
    assert (
        fake.users["relay"]["tags"] == "" and fake.users["worker"]["tags"] == ""
    )  # no management access
    assert set(fake.policies) == {("/ai-lab", "ai-lab-work"), ("/ai-lab", "ai-lab-dead")}
    assert fake.limits["/ai-lab"] == provisioning.VHOST_LIMITS
    assert any("guest" in line for line in done)
    assert provisioning.verify(client, _state()) == []


def test_the_virtual_host_name_is_url_encoded_in_every_path(fake) -> None:
    provisioning.apply(_client(fake), _state())

    # "/ai-lab" must travel as %2Fai-lab; sent raw, the slash would be read as a path separator
    assert "vhosts/%2Fai-lab" in fake.raw_paths
    assert "permissions/%2Fai-lab/worker" in fake.raw_paths
    for path in fake.raw_paths:
        segments = path.split("/")
        assert "ai-lab" not in segments and "" not in segments, (
            path
        )  # a raw "/ai-lab" would split in two


def test_applying_twice_gives_the_same_broker(fake) -> None:
    client = _client(fake)
    provisioning.apply(client, _state())
    before = (dict(fake.permissions), dict(fake.policies), dict(fake.limits))

    done = provisioning.apply(client, _state())

    assert before == (fake.permissions, fake.policies, fake.limits)
    assert not any("guest" in line for line in done)  # nothing left to remove


def test_verify_reports_each_kind_of_drift(fake) -> None:
    client = _client(fake)
    provisioning.apply(client, _state())
    fake.permissions[("/ai-lab", "worker")]["write"] = ".*"
    del fake.policies[("/ai-lab", "ai-lab-dead")]
    fake.limits["/ai-lab"]["max-queues"] = 9999
    fake.users["guest"] = {}

    problems = " | ".join(provisioning.verify(client, _state()))

    assert "worker's permissions differ" in problems
    assert "policy ai-lab-dead is missing" in problems
    assert "vhost limits" in problems
    assert "guest user still exists" in problems


def test_verify_on_an_empty_broker_says_the_virtual_host_is_missing(fake) -> None:
    assert provisioning.verify(_client(fake), _state()) == ["virtual host /ai-lab does not exist"]


def test_a_management_plugin_that_is_still_starting_is_waited_for(fake, monkeypatch) -> None:
    monkeypatch.setattr(provisioning.time, "sleep", lambda s: None)
    fake.fail_next = 2

    provisioning.apply(_client(fake, wait=30), _state())

    assert "/ai-lab" in fake.vhosts


def test_an_error_names_the_call_and_never_the_passwords(fake) -> None:
    fake.fail_next = 1
    with pytest.raises(provisioning.ProvisioningError) as caught:
        provisioning.apply(_client(fake, wait=0.0), _state())

    assert "503" in str(caught.value)
    assert RELAY_PW not in str(caught.value) and WORKER_PW not in str(caught.value)
