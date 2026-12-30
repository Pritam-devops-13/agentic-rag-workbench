"""scripts/release.py: versioned images, the rolling deploy and its automatic rollback, and the canary. A fake shell
stands in for docker, so these tests decide nothing about Docker itself: they check what would be asked of it, in
which order, with which image tag, and what is refused before anything runs."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
import scripts.release as release
import yaml

pytestmark = pytest.mark.unit

BASE_GATEWAY = release.GATEWAY_BASE.read_text()
LABELS = {
    "com.docker.compose.project": "ai-engineer-mlflow",
    "com.docker.compose.project.working_dir": "/repo/docker",
    "com.docker.compose.project.config_files": "/repo/docker/docker-compose.mlflow.yml,/repo/docker/docker-compose.messaging.yml",
}


class FakeShell:
    """Records every command. ``failing`` makes a command fail when its text contains a fragment ("text", or
    "text@tag" to fail only while the image tag being deployed is ``tag``)."""

    dry_run = False

    def __init__(
        self, *, labels=None, tags=("old", "new", "latest"), running="old", failing=()
    ) -> None:
        self.calls: list[SimpleNamespace] = []
        self.labels = LABELS if labels is None else labels
        self.tags, self.running, self.failing = list(tags), running, list(failing)
        self.dirty = False
        self.canary_health = "healthy"
        self.on_call = None  # a hook: called with each command before it is answered

    def run(self, args, *, env=None, mutating=False, stream=False):
        self.calls.append(SimpleNamespace(args=list(args), env=env or {}, mutating=mutating))
        if self.on_call:
            self.on_call(list(args))
        line = " ".join(args)
        out, code = "", 0
        if args[:2] == ["docker", "ps"]:
            out = "abc123\n" if self.labels else ""
        elif args[:2] == ["docker", "inspect"] and "{{json .Config.Labels}}" in args:
            out = json.dumps(self.labels)
        elif args[:2] == ["docker", "inspect"] and "{{.Image}}" in args:
            out = "sha256:aaaaaaaaaaaabbbbbbbbbbbbcccccccc\n"
        elif args[:2] == ["docker", "tag"]:
            self.tags.append(args[3].split(":", 1)[1])
        elif args[:2] == ["docker", "inspect"] and "{{.State.Health.Status}}" in args:
            out = f"{self.canary_health}\n"
        elif args[:2] == ["docker", "inspect"] and "{{.Config.Image}}" in args:
            out = f"{release.IMAGE}:{self.running}\n"
        elif args[:3] == ["docker", "image", "inspect"]:
            code = 0 if args[3].split(":", 1)[1] in self.tags else 1
        elif args[:3] == ["docker", "image", "ls"]:
            out = "\n".join(
                json.dumps({"Tag": t, "ID": f"sha256:{t:0<12}", "CreatedSince": "1 hour ago"})
                for t in self.tags
            )
        elif args[:3] == ["git", "rev-parse", "--short=12"]:
            out = "0123456789ab\n"
        elif args[:2] == ["git", "status"]:
            out = " M file\n" if self.dirty else ""
        elif "compose" in args and "ps" in args:
            out = "abc123\n"
        for fragment in self.failing:
            text, _, only_tag = fragment.partition("@")
            if text in line and (not only_tag or (env or {}).get("API_IMAGE_TAG") == only_tag):
                code = 1
        return subprocess.CompletedProcess(args, code, out, "")

    def commands(self, *words: str) -> list[list[str]]:
        return [c.args for c in self.calls if all(w in c.args for w in words)]

    def mutations(self) -> list[SimpleNamespace]:
        return [c for c in self.calls if c.mutating]


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(release, "STATE_DIR", tmp_path / ".release")
    monkeypatch.setattr(release, "HISTORY_PATH", tmp_path / ".release" / "history.json")
    monkeypatch.setattr(release, "CANARY_PATH", tmp_path / ".release" / "canary.json")
    monkeypatch.setattr(release, "GATEWAY_CANARY", tmp_path / "apisix.canary.yaml")
    monkeypatch.setattr(release, "smoke", lambda *a, **k: True)
    monkeypatch.setattr(release, "sample", lambda *a, **k: {})
    monkeypatch.setattr(release.time, "sleep", lambda s: None)
    monkeypatch.delenv("RELEASE_PROJECT", raising=False)
    return tmp_path


def stack(shell: FakeShell | None = None) -> release.Stack:
    return release.detect_stack(shell or FakeShell())


def history() -> list[dict]:
    return json.loads(release.HISTORY_PATH.read_text())


# ── the gateway file ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("percent", [0, 1, 10, 25, 50, 99, 100])
def test_the_canary_gets_exactly_its_share_whatever_it_is(percent) -> None:
    config = yaml.safe_load(release.with_canary(BASE_GATEWAY, percent))
    nodes = next(u for u in config["upstreams"] if u["id"] == "api")["nodes"]

    share = nodes["api-canary:8001"] / sum(nodes.values())

    assert share == pytest.approx(percent / 100)
    assert nodes["api:8001"] == nodes["api-2:8001"] == 100 - percent


def test_only_the_upstream_nodes_change_and_the_result_is_still_a_valid_gateway_file() -> None:
    changed = release.with_canary(BASE_GATEWAY, 10)

    removed = [row for row in BASE_GATEWAY.splitlines() if row not in changed.splitlines()]
    added = [row for row in changed.splitlines() if row not in BASE_GATEWAY.splitlines()]
    assert [row.strip() for row in removed] == ['"api:8001": 1', '"api-2:8001": 1']
    assert [row.strip() for row in added] == [
        '"api:8001": 90',
        '"api-2:8001": 90',
        '"api-canary:8001": 20',
    ]
    before, after = yaml.safe_load(BASE_GATEWAY), yaml.safe_load(changed)
    assert (
        before["routes"] == after["routes"] and before["plugin_configs"] == after["plugin_configs"]
    )


@pytest.mark.parametrize("bad", [-1, 101])
def test_a_share_outside_zero_to_one_hundred_is_refused(bad) -> None:
    with pytest.raises(release.ReleaseError, match="0 to 100"):
        release.with_canary(BASE_GATEWAY, bad)


def test_a_gateway_file_that_no_longer_looks_as_expected_is_an_error_not_a_silent_no_canary() -> (
    None
):
    with pytest.raises(release.ReleaseError, match="expected"):
        release.with_canary(BASE_GATEWAY.replace('"api-2:8001": 1', '"api-3:8001": 1'), 10)


# ── images ───────────────────────────────────────────────────────────────────


def test_a_clean_tree_is_tagged_with_its_commit_and_a_dirty_one_never_reuses_a_tag() -> None:
    first = release.version_tag("0123456789ab", True, datetime(2026, 10, 23, 10, 0, 0, tzinfo=UTC))
    second = release.version_tag("0123456789ab", True, datetime(2026, 10, 23, 10, 0, 1, tzinfo=UTC))

    assert release.version_tag("0123456789ab", False) == "0123456789ab"
    assert first == "0123456789ab-dirty-20261023100000" and second != first


@pytest.mark.parametrize("bad", ["", "a b", "../x", "-x", ".x", "x;rm -rf /", "x" * 200, "a:b"])
def test_an_unusable_tag_is_refused_before_anything_runs(bad) -> None:
    with pytest.raises(release.ReleaseError):
        release.check_tag(bad)


def test_build_tags_the_commit_and_latest_and_records_the_revision_on_the_image() -> None:
    shell = FakeShell()

    tag = release.build(shell)

    assert tag == "0123456789ab"
    [command] = shell.commands("docker", "build")
    assert command[command.index("-f") + 1] == "docker/Dockerfile.agent"
    assert f"{release.IMAGE}:0123456789ab" in command and f"{release.IMAGE}:latest" in command
    assert "org.opencontainers.image.revision=0123456789ab" in command
    assert "--no-cache" not in command and command[-1] == "."
    assert history()[-1]["action"] == "build"


def test_build_can_leave_latest_alone_and_marks_an_uncommitted_tree() -> None:
    shell = FakeShell()
    shell.dirty = True

    tag = release.build(shell, latest=False)

    assert (
        "-dirty-" in tag and f"{release.IMAGE}:latest" not in shell.commands("docker", "build")[0]
    )
    assert history()[-1]["dirty"] is True


def test_a_failed_build_is_an_error_and_records_nothing() -> None:
    with pytest.raises(release.ReleaseError, match="build failed"):
        release.build(FakeShell(failing=["docker build"]))

    assert not release.HISTORY_PATH.exists()


# ── finding the running stack ────────────────────────────────────────────────


def test_the_compose_files_and_project_come_from_the_running_api_container() -> None:
    found = stack()

    assert found.project == "ai-engineer-mlflow" and found.workdir == "/repo/docker"
    command = found.compose("up", "-d")
    assert command[:6] == [
        "docker",
        "compose",
        "-p",
        "ai-engineer-mlflow",
        "--project-directory",
        "/repo/docker",
    ]
    assert command.count("-f") == 2 and command[-2:] == ["up", "-d"]


def test_no_running_stack_is_an_error_that_says_what_to_do() -> None:
    with pytest.raises(release.ReleaseError, match="start the stack"):
        release.detect_stack(FakeShell(labels={}))


def test_two_stacks_with_an_api_service_must_be_told_apart() -> None:
    other = {**LABELS, "com.docker.compose.project": "ai-lab-chaos"}

    class Two(FakeShell):
        def run(self, args, **kw):
            result = super().run(args, **kw)
            if args[:2] == ["docker", "ps"]:
                return subprocess.CompletedProcess(args, 0, "a\nb\n", "")
            if args[:2] == ["docker", "inspect"] and "{{json .Config.Labels}}" in args:
                return subprocess.CompletedProcess(
                    args, 0, json.dumps(LABELS if args[-1] == "a" else other), ""
                )
            return result

    with pytest.raises(release.ReleaseError, match="several compose projects"):
        release.detect_stack(Two())
    assert release.detect_stack(Two(), "ai-lab-chaos").project == "ai-lab-chaos"


# ── deploy ───────────────────────────────────────────────────────────────────


def ups(shell: FakeShell) -> list[list[str]]:
    return [c.args for c in shell.mutations() if "up" in c.args]


def test_a_deploy_moves_one_replica_at_a_time_then_the_rest_and_never_builds() -> None:
    shell = FakeShell()

    code = release.deploy(shell, stack(shell), "new")

    assert code == 0
    first, second, rest = ups(shell)
    assert first[-1] == "api" and second[-1] == "api-2"
    assert (
        "--no-deps" in first and "--no-deps" in second and "--wait" in first and "--wait" in second
    )
    assert "api" not in rest[-3:] and "--no-deps" not in rest and "--wait" in rest
    assert all("--build" not in c for c in ups(shell))
    assert all(c.env["API_IMAGE_TAG"] == "new" for c in shell.mutations())
    assert history()[-1] == {**history()[-1], "action": "deploy", "tag": "new", "previous": "old"}


def test_deploying_what_is_already_running_does_nothing() -> None:
    shell = FakeShell(running="new")

    assert release.deploy(shell, stack(shell), "new") == 0
    assert shell.mutations() == []


def test_a_version_that_does_not_exist_is_refused_and_nothing_is_built_or_started() -> None:
    shell = FakeShell(tags=("old",))

    with pytest.raises(release.ReleaseError, match="does not exist"):
        release.deploy(shell, stack(shell), "ghost")

    assert shell.mutations() == [] and not shell.commands("docker", "build")


def test_when_the_second_replica_will_not_start_the_first_is_not_left_on_the_new_version() -> None:
    shell = FakeShell(failing=["--wait-timeout 180 api-2@new"])

    code = release.deploy(shell, stack(shell), "new")

    assert code == 1
    tags_in_order = [c.env["API_IMAGE_TAG"] for c in shell.mutations() if "up" in c.args]
    assert tags_in_order[:2] == ["new", "new"], "it tried the new version on api and api-2"
    assert tags_in_order[2:5] == ["old", "old", "old"], (
        "then put everything back on the previous version"
    )
    assert [h["action"] for h in history()][-2:] == ["deploy-failed", "auto-rollback"]


def test_a_gateway_that_does_not_answer_after_the_deploy_also_rolls_back(monkeypatch) -> None:
    shell = FakeShell()
    answers = iter([False, True])
    monkeypatch.setattr(release, "smoke", lambda *a, **k: next(answers))

    assert release.deploy(shell, stack(shell), "new") == 1
    assert shell.mutations()[-1].env["API_IMAGE_TAG"] == "old"


def test_automatic_rollback_can_be_switched_off() -> None:
    shell = FakeShell(failing=["--wait-timeout 180 api-2@new"])

    assert release.deploy(shell, stack(shell), "new", auto_rollback=False) == 1
    assert all(c.env["API_IMAGE_TAG"] == "new" for c in shell.mutations())


# ── rollback ─────────────────────────────────────────────────────────────────


def test_rollback_goes_back_to_the_version_before_and_moves_latest_with_it() -> None:
    shell = FakeShell()
    release.deploy(shell, stack(shell), "new")
    shell = FakeShell(running="new")

    code = release.rollback(shell, stack(shell))

    assert code == 0
    assert {c.env["API_IMAGE_TAG"] for c in shell.mutations() if "up" in c.args} == {"old"}
    assert [f"{release.IMAGE}:old", f"{release.IMAGE}:latest"] == shell.commands("docker", "tag")[
        0
    ][2:4]
    assert history()[-1]["action"] == "rollback" and history()[-1]["tag"] == "old"


def test_rollback_to_a_named_version_can_leave_latest_where_it_is() -> None:
    shell = FakeShell(running="new")

    release.rollback(shell, stack(shell), "old", move_latest=False)

    assert not shell.commands("docker", "tag")


def test_rollback_with_no_history_and_no_name_asks_for_one() -> None:
    shell = FakeShell()

    with pytest.raises(release.ReleaseError, match="no earlier version"):
        release.rollback(shell, stack(shell))


def test_rollback_to_a_version_that_was_removed_is_refused() -> None:
    shell = FakeShell(tags=("new",), running="new")

    with pytest.raises(release.ReleaseError, match="does not exist"):
        release.rollback(shell, stack(shell), "old")


def test_a_failed_rollback_does_not_move_latest() -> None:
    shell = FakeShell(running="new", failing=["--wait-timeout 180 api-2@old"])

    assert release.rollback(shell, stack(shell), "old") == 1
    assert not shell.commands("docker", "tag")


# ── the canary ───────────────────────────────────────────────────────────────


def test_a_canary_starts_at_zero_on_its_own_tag_beside_the_stable_replicas(isolated) -> None:
    shell = FakeShell()

    release.canary_start(shell, stack(shell), "new", 10)

    replica, gateway = [c for c in shell.mutations() if "up" in c.args]
    assert replica.args[-1] == "api-canary" and gateway.args[-1] == "apisix", (
        "the replica first, the gateway after"
    )
    for up in (replica, gateway):
        assert (
            up.env["CANARY_IMAGE_TAG"] == "new" and "--no-deps" in up.args and "--wait" in up.args
        )
        assert up.env["API_IMAGE_TAG"] == "old", "the stable replicas keep the version they run"
        files = [up.args[i + 1] for i, a in enumerate(up.args) if a == "-f"]
        assert files[-1].endswith("docker-compose.canary.yml")
    assert json.loads(release.CANARY_PATH.read_text()) == {
        "tag": "new",
        "percent": 10,
        "stable": "old",
    }
    nodes = yaml.safe_load(release.GATEWAY_CANARY.read_text())["upstreams"][0]["nodes"]
    assert nodes == {"api:8001": 90, "api-2:8001": 90, "api-canary:8001": 20}


def test_the_canary_overlay_for_monitoring_is_added_when_monitoring_runs() -> None:
    labels = {
        **LABELS,
        "com.docker.compose.project.config_files": LABELS["com.docker.compose.project.config_files"]
        + ",/repo/docker/docker-compose.monitoring.yml",
    }
    shell = FakeShell(labels=labels)

    release.canary_start(shell, stack(shell), "new", 0)

    ups_ = [c for c in shell.mutations() if "up" in c.args]
    assert ups_ and all(
        any(a.endswith("docker-compose.canary-monitoring.yml") for a in c.args) for c in ups_
    )


def test_a_canary_needs_a_version_that_exists_and_differs_from_the_stable_one() -> None:
    shell = FakeShell(tags=("old",))
    with pytest.raises(release.ReleaseError, match="does not exist"):
        release.canary_start(shell, stack(shell), "ghost", 10)
    with pytest.raises(release.ReleaseError, match="different version"):
        release.canary_start(shell, stack(shell), "old", 10)
    assert shell.mutations() == [] and not release.CANARY_PATH.exists()


def test_only_one_canary_at_a_time() -> None:
    shell = FakeShell()
    release.canary_start(shell, stack(shell), "new", 0)

    with pytest.raises(release.ReleaseError, match="already running"):
        release.canary_start(shell, stack(shell), "new", 0)


def test_a_canary_that_will_not_start_is_removed_again() -> None:
    shell = FakeShell(failing=["--wait-timeout 180 api-canary"])

    assert release.canary_start(shell, stack(shell), "new", 10) == 1
    assert not release.CANARY_PATH.exists() and not release.GATEWAY_CANARY.exists()
    assert shell.commands("rm", "-sf", "api-canary")


def test_ramping_up_rewrites_the_gateway_file_in_place_and_remembers_the_share() -> None:
    shell = FakeShell()
    release.canary_start(shell, stack(shell), "new", 0)
    inode = release.GATEWAY_CANARY.stat().st_ino

    release.canary_set(shell, stack(shell), 50)

    assert release.GATEWAY_CANARY.stat().st_ino == inode, (
        "the container's bind mount must keep seeing the same file"
    )
    assert (
        yaml.safe_load(release.GATEWAY_CANARY.read_text())["upstreams"][0]["nodes"][
            "api-canary:8001"
        ]
        == 100
    )
    assert json.loads(release.CANARY_PATH.read_text())["percent"] == 50


def test_traffic_is_never_sent_to_a_canary_that_is_not_healthy() -> None:
    shell = FakeShell()
    release.canary_start(shell, stack(shell), "new", 0)
    shell.canary_health = "unhealthy"

    with pytest.raises(release.ReleaseError, match="not healthy"):
        release.canary_set(shell, stack(shell), 10)

    assert json.loads(release.CANARY_PATH.read_text())["percent"] == 0
    assert release.canary_set(shell, stack(shell), 0) == 0, "taking traffic away is always allowed"


def test_the_node_leaves_the_gateway_file_before_the_replica_is_removed() -> None:
    shell = FakeShell()
    release.canary_start(shell, stack(shell), "new", 50)
    seen: dict[str, bool] = {}

    def watch(args: list[str]) -> None:
        if "rm" in args and "api-canary" in args:
            seen["still_listed"] = "api-canary:8001" in release.GATEWAY_CANARY.read_text()

    shell.on_call = watch
    release.canary_abort(shell, stack(shell))

    assert seen == {"still_listed": False}


def test_setting_a_share_without_a_canary_is_an_error() -> None:
    with pytest.raises(release.ReleaseError, match="no canary"):
        release.canary_set(FakeShell(), stack(), 10)


def test_aborting_takes_traffic_away_first_then_removes_the_replica_and_restores_the_gateway() -> (
    None
):
    shell = FakeShell()
    release.canary_start(shell, stack(shell), "new", 50)
    shell.calls.clear()

    release.canary_abort(shell, stack(shell))

    order = [("rm" if "rm" in c.args else "up") for c in shell.mutations()]
    assert order == ["rm", "up"]
    restore = shell.mutations()[-1].args
    assert restore[-1] == "apisix" and not any(
        a.endswith("docker-compose.canary.yml") for a in restore
    )
    assert not release.CANARY_PATH.exists() and not release.GATEWAY_CANARY.exists()
    assert history()[-1]["action"] == "canary-abort"


def test_aborting_when_there_is_no_canary_is_harmless() -> None:
    shell = FakeShell()

    assert release.canary_abort(shell, stack(shell)) == 0


def test_promoting_moves_the_stable_replicas_to_the_canary_version_then_removes_the_canary() -> (
    None
):
    shell = FakeShell()
    release.canary_start(shell, stack(shell), "new", 50)
    shell.calls.clear()

    assert release.canary_promote(shell, stack(shell)) == 0

    rolled = [
        c for c in shell.mutations() if "up" in c.args and c.env.get("API_IMAGE_TAG") == "new"
    ]
    assert [c.args[-1] for c in rolled[:2]] == ["api", "api-2"]
    assert all(any(a.endswith("docker-compose.canary.yml") for a in c.args) for c in rolled), (
        "while the canary exists every command keeps its overlay, or the gateway would lose it"
    )
    assert not release.CANARY_PATH.exists() and history()[-2]["action"] == "promote"


def test_a_failed_promotion_leaves_the_canary_where_it_is() -> None:
    shell = FakeShell()
    release.canary_start(shell, stack(shell), "new", 50)
    shell.failing = ["--wait-timeout 180 api-2@new"]

    assert release.canary_promote(shell, stack(shell)) == 1
    assert release.CANARY_PATH.exists()


def test_promoting_without_a_canary_is_an_error() -> None:
    with pytest.raises(release.ReleaseError, match="nothing to promote"):
        release.canary_promote(FakeShell(), stack())


def test_a_deploy_during_a_canary_keeps_the_canary_overlay_and_its_tag() -> None:
    shell = FakeShell(tags=("old", "new", "newer", "latest"))
    release.canary_start(shell, stack(shell), "new", 10)
    shell.calls.clear()

    release.deploy(shell, stack(shell), "newer")

    assert all(c.env["CANARY_IMAGE_TAG"] == "new" for c in shell.mutations())
    assert all(
        any(a.endswith("docker-compose.canary.yml") for a in c.args)
        for c in shell.mutations()
        if "up" in c.args
    )


# ── dry run, pruning, the command line ───────────────────────────────────────


def test_a_dry_run_prints_what_would_change_and_runs_only_reads(monkeypatch, capsys) -> None:
    ran: list[list[str]] = []
    monkeypatch.setattr(
        release.subprocess,
        "run",
        lambda args, **kw: ran.append(args) or subprocess.CompletedProcess(args, 0, "", ""),
    )
    shell = release.Shell(dry_run=True)

    shell.run(["docker", "compose", "up", "-d"], mutating=True, env={"API_IMAGE_TAG": "x"})
    shell.run(["docker", "ps"])

    assert ran == [["docker", "ps"]]
    assert "[dry run] API_IMAGE_TAG=x docker compose up -d" in capsys.readouterr().out


def test_pruning_keeps_the_newest_and_never_the_running_canary_or_latest_image(capsys) -> None:
    shell = FakeShell(tags=("latest", "t5", "t4", "run", "t3", "t2", "t1"), running="run")
    release.write_json(release.CANARY_PATH, {"tag": "t4"})

    release.prune(shell, stack(shell), keep=2, apply=True)

    removed = [command[-1].split(":")[1] for command in shell.commands("docker", "rmi")]
    assert removed == ["t2", "t1"], (
        "the two newest unprotected versions (t5, t3) stay; the running one, the canary (t4) and latest are protected"
    )


def test_pruning_only_lists_without_apply() -> None:
    shell = FakeShell(tags=("latest", "a", "b", "c"), running="a")

    release.prune(shell, stack(shell), keep=1, apply=False)

    assert not shell.commands("docker", "rmi")


def test_the_command_line_reports_a_refusal_without_a_traceback_and_exits_two(capsys) -> None:
    shell = FakeShell(tags=("old",))

    code = release.main(["deploy", "ghost"], shell=shell)

    assert code == 2 and "does not exist" in capsys.readouterr().err


def test_the_command_line_reaches_every_command() -> None:
    shell = FakeShell()

    assert release.main(["tags"], shell=shell) == 0
    assert release.main(["canary", "start", "new", "--percent", "5"], shell=shell) == 0
    assert release.main(["canary", "set", "20"], shell=shell) == 0
    assert release.main(["canary", "status"], shell=shell) == 0
    assert release.main(["canary", "abort"], shell=shell) == 0
    assert release.main(["deploy", "new"], shell=shell) == 0
    shell.running = "new"
    assert release.main(["rollback"], shell=shell) == 0
    assert release.main(["prune"], shell=shell) == 0


def test_a_dry_run_leaves_no_state_behind_and_still_validates(monkeypatch, capsys) -> None:
    monkeypatch.setattr(release, "_dry_run", True)
    shell = FakeShell()
    shell.dry_run = True

    release.canary_start(shell, stack(shell), "new", 10)
    release.canary_abort(shell, stack(shell))

    assert not release.CANARY_PATH.exists() and not release.GATEWAY_CANARY.exists()
    assert not release.HISTORY_PATH.exists()
    with pytest.raises(release.ReleaseError, match="0 to 100"):
        release.write_gateway(150)


def test_a_running_latest_is_pinned_under_a_permanent_name_so_a_rollback_has_somewhere_to_go() -> (
    None
):
    shell = FakeShell(running="latest", tags=("latest", "new"))

    code = release.deploy(shell, stack(shell), "new")

    assert code == 0 and "pinned-aaaaaaaaaaaa" in shell.tags
    pin = shell.commands("docker", "tag")[0]
    assert pin[2:] == [
        "sha256:aaaaaaaaaaaabbbbbbbbbbbbcccccccc",
        f"{release.IMAGE}:pinned-aaaaaaaaaaaa",
    ]
    assert history()[-1]["previous"] == "pinned-aaaaaaaaaaaa", "never the moving label"
    back = FakeShell(running="new", tags=("latest", "new", "pinned-aaaaaaaaaaaa"))
    assert release.rollback(back, stack(back)) == 0
    assert back.mutations()[0].env["API_IMAGE_TAG"] == "pinned-aaaaaaaaaaaa"


def test_a_dry_run_canary_plan_names_the_overlay_and_the_canary_tag(monkeypatch, capsys) -> None:
    monkeypatch.setattr(release, "_dry_run", True)
    shell = FakeShell()
    shell.dry_run = True

    release.canary_start(shell, stack(shell), "new", 10)

    ups_ = [c for c in shell.mutations() if "up" in c.args]
    assert ups_ and all(c.env["CANARY_IMAGE_TAG"] == "new" for c in ups_)
    assert all(any(a.endswith("docker-compose.canary.yml") for a in c.args) for c in ups_)


def test_a_gateway_file_rewritten_within_the_same_second_still_gets_a_newer_modification_time(
    tmp_path,
) -> None:
    """APISIX compares the file's modification time in whole seconds: an equal one means "unchanged"."""
    path = tmp_path / "apisix.canary.yaml"
    release.write_in_place(path, "first\n")
    inode, first = path.stat().st_ino, int(path.stat().st_mtime)

    for number in range(5):  # all within the same second
        release.write_in_place(path, f"change {number}\n")
        assert int(path.stat().st_mtime) > first
        first = int(path.stat().st_mtime)

    assert path.read_text() == "change 4\n" and path.stat().st_ino == inode
