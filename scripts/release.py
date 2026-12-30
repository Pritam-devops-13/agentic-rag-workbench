"""Releases: versioned images, a rolling deploy with automatic rollback, and a canary at the gateway.

Everything here drives the same `docker compose` stack you already run; it finds your compose files and project from
the running `api` container, so there is nothing to configure. See docs/releases.md for the runbook.

    python scripts/release.py build                      # image ai-engineer-api-local:<git sha> (and :latest)
    python scripts/release.py tags                       # what images exist, which one is running
    python scripts/release.py deploy <tag>               # api, then api-2, then the rest; rolls back if one is unhealthy
    python scripts/release.py rollback [<tag>]           # back to the previous (or a named) version, and move :latest
    python scripts/release.py canary start <tag> --percent 10   # one extra replica on <tag> gets 10% of requests
    python scripts/release.py canary set 50              # ramp up (hot reload, no restart)
    python scripts/release.py canary status             # who serves what, and the canary's error rate
    python scripts/release.py canary promote            # deploy the canary's version everywhere, then remove it
    python scripts/release.py canary abort              # all traffic back to the stable replicas, canary removed
    python scripts/release.py --dry-run deploy <tag>     # print what would run, change nothing

Never builds under an existing tag: a deploy or rollback to a tag that does not exist is an error, not a build of
whatever is checked out.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DOCKER_DIR = ROOT / "docker"
IMAGE = "ai-engineer-api-local"
DOCKERFILE = "docker/Dockerfile.agent"
STATE_DIR = ROOT / ".release"
HISTORY_PATH = STATE_DIR / "history.json"
CANARY_PATH = STATE_DIR / "canary.json"
GATEWAY_BASE = DOCKER_DIR / "apisix" / "apisix.yaml"
GATEWAY_CANARY = DOCKER_DIR / "apisix" / "apisix.canary.yaml"
CANARY_OVERLAY = DOCKER_DIR / "docker-compose.canary.yml"
CANARY_MONITORING_OVERLAY = DOCKER_DIR / "docker-compose.canary-monitoring.yml"
MONITORING_OVERLAY = "docker-compose.monitoring.yml"
ROLLING_ORDER = ("api", "api-2")
TAG_PATTERN = re.compile(r"^\w[\w.-]{0,127}$", re.ASCII)
WAIT_TIMEOUT = 180
SAMPLE_REQUESTS = 40


class ReleaseError(Exception):
    """Something the operator must know and fix; printed without a traceback."""


# ── the gateway file ─────────────────────────────────────────────────────────

_UPSTREAM_NODES = re.compile(r'(?P<indent> +)"api:8001": 1\n +"api-2:8001": 1\n')


def with_canary(base: str, percent: int) -> str:
    """The gateway file with the canary added to the API upstream, taking ``percent`` of the traffic.

    The stable replicas get weight ``100 - percent`` each and the canary ``2 * percent``, so the canary's share is
    exactly ``percent``/100 whatever the weights' sum. 0 keeps the node in the file with weight 0 (no requests).
    """
    if not 0 <= percent <= 100:
        raise ReleaseError("the canary share is a whole number from 0 to 100")
    found = list(_UPSTREAM_NODES.finditer(base))
    if len(found) != 1:
        raise ReleaseError(
            "docker/apisix/apisix.yaml no longer has the expected `api:8001` / `api-2:8001` nodes in one "
            "upstream; update with_canary() in scripts/release.py"
        )
    match = found[0]
    indent, stable = match["indent"], 100 - percent
    nodes = (
        f'{indent}"api:8001": {stable}\n'
        f'{indent}"api-2:8001": {stable}\n'
        f'{indent}"api-canary:8001": {2 * percent}\n'
    )
    return base[: match.start()] + nodes + base[match.end() :]


# ── running commands ─────────────────────────────────────────────────────────


class Shell:
    """The only place commands run, so tests can replace it. In dry-run mode a command that changes something is
    printed instead of run (``mutating=True``); reads still run, so the plan is based on the real state."""

    def __init__(self, *, dry_run: bool = False) -> None:
        self.dry_run = dry_run

    def run(
        self,
        args: list[str],
        *,
        env: dict[str, str] | None = None,
        mutating: bool = False,
        stream: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        if mutating and self.dry_run:
            shown = " ".join(f"{k}={v}" for k, v in (env or {}).items())
            print(f"[dry run] {shown} {' '.join(args)}".strip())
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.run(
            args,
            env={**os.environ, **(env or {})},
            cwd=ROOT,
            capture_output=not stream,
            text=True,
            check=False,
        )


@dataclass
class Stack:
    """The running compose project: where it lives and which files it was started with."""

    project: str
    workdir: str
    files: list[str]
    env_file: str | None = None
    extra_files: list[str] = field(default_factory=list)

    def compose(self, *args: str) -> list[str]:
        command = ["docker", "compose", "-p", self.project, "--project-directory", self.workdir]
        for file in [*self.files, *self.extra_files]:
            command += ["-f", file]
        if self.env_file:
            command += ["--env-file", self.env_file]
        return [*command, *args]


def detect_stack(shell: Shell, project: str | None = None) -> Stack:
    """Read the project and compose files from the running ``api`` container's labels."""
    project = project or os.getenv("RELEASE_PROJECT")
    found = shell.run(
        ["docker", "ps", "--filter", "label=com.docker.compose.service=api", "--format", "{{.ID}}"]
    ).stdout.split()
    candidates: dict[str, dict[str, str]] = {}
    for container in found:
        raw = shell.run(["docker", "inspect", "-f", "{{json .Config.Labels}}", container]).stdout
        labels = json.loads(raw or "{}")
        candidates[labels.get("com.docker.compose.project", "")] = labels
    if project:
        labels = candidates.get(project)
        if labels is None:
            raise ReleaseError(
                f"no running `api` container belongs to the compose project {project!r}"
            )
    elif len(candidates) == 1:
        project, labels = next(iter(candidates.items()))
    elif not candidates:
        raise ReleaseError(
            "no running `api` container found: start the stack first, or name it with --project"
        )
    else:
        raise ReleaseError(
            f"several compose projects run an `api` service ({', '.join(sorted(candidates))}): "
            "choose one with --project (or RELEASE_PROJECT)"
        )
    files = labels.get("com.docker.compose.project.config_files", "").split(",")
    if not files or not all(files):
        raise ReleaseError("the running api container does not say which compose files started it")
    env_file = ROOT / ".env"
    return Stack(
        project=project,
        workdir=labels.get("com.docker.compose.project.working_dir", str(DOCKER_DIR)),
        files=files,
        env_file=str(env_file) if env_file.exists() else None,
    )


# ── state kept between runs ──────────────────────────────────────────────────


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


_dry_run = False  # set by main(): a dry run must leave no state behind either


def write_json(path: Path, value: Any) -> None:
    if _dry_run:
        return
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + "\n")


def record(action: str, tag: str | None, previous: str | None, **extra: Any) -> None:
    history = read_json(HISTORY_PATH, [])
    history.append(
        {
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "action": action,
            "tag": tag,
            "previous": previous,
            **extra,
        }
    )
    write_json(HISTORY_PATH, history[-200:])


# ── images ───────────────────────────────────────────────────────────────────


def check_tag(tag: str) -> str:
    if not TAG_PATTERN.match(tag) or tag in {"", "."}:
        raise ReleaseError(f"{tag!r} is not a usable image tag")
    return tag


def git_revision(shell: Shell) -> tuple[str, bool]:
    sha = shell.run(["git", "rev-parse", "--short=12", "HEAD"]).stdout.strip()
    if not sha:
        raise ReleaseError("cannot read the git revision: is this a git checkout with a commit?")
    dirty = bool(shell.run(["git", "status", "--porcelain"]).stdout.strip())
    return sha, dirty


def version_tag(sha: str, dirty: bool, now: datetime | None = None) -> str:
    """The commit; an uncommitted tree gets a timestamp too, so a second dirty build never reuses a tag."""
    if not dirty:
        return sha
    return f"{sha}-dirty-{(now or datetime.now(UTC)).strftime('%Y%m%d%H%M%S')}"


def tag_exists(shell: Shell, tag: str) -> bool:
    return shell.run(["docker", "image", "inspect", f"{IMAGE}:{tag}"]).returncode == 0


def require_tag(shell: Shell, tag: str) -> None:
    if not tag_exists(shell, check_tag(tag)):
        raise ReleaseError(
            f"image {IMAGE}:{tag} does not exist on this machine. "
            "Nothing is built for you here: build it (`python scripts/release.py build`) or load it first."
        )


def build(shell: Shell, *, latest: bool = True) -> str:
    sha, dirty = git_revision(shell)
    tag = version_tag(sha, dirty)
    command = [
        "docker", "build", "-f", DOCKERFILE,
        "-t", f"{IMAGE}:{tag}",
        "--label", f"org.opencontainers.image.revision={sha}",
    ]  # fmt: skip
    if latest:
        command += ["-t", f"{IMAGE}:latest"]
    result = shell.run([*command, "."], mutating=True, stream=True)
    if result.returncode != 0:
        raise ReleaseError("docker build failed")
    record("build", tag, None, dirty=dirty)
    print(f"built {IMAGE}:{tag}" + (" (also :latest)" if latest else ""))
    if dirty:
        print(
            "note: the working tree has uncommitted changes, so this image is not reproducible from a commit"
        )
    print(f"deploy it:   python scripts/release.py deploy {tag}")
    return tag


@dataclass(frozen=True)
class ImageInfo:
    tag: str
    image_id: str
    created: str


def local_images(shell: Shell) -> list[ImageInfo]:
    out = shell.run(
        ["docker", "image", "ls", IMAGE, "--no-trunc", "--format", "{{json .}}"]
    ).stdout.splitlines()
    images = []
    for line in out:
        row = json.loads(line)
        if row.get("Tag") not in (None, "", "<none>"):
            images.append(
                ImageInfo(
                    row["Tag"], row["ID"].removeprefix("sha256:")[:12], row.get("CreatedSince", "")
                )
            )
    return images


def running_tag(shell: Shell, stack: Stack) -> str | None:
    """The tag the `api` service is running now, read from the container itself."""
    container = shell.run(stack.compose("ps", "-q", "api")).stdout.split()
    if not container:
        return None
    image = shell.run(["docker", "inspect", "-f", "{{.Config.Image}}", container[0]]).stdout.strip()
    name, _, tag = image.rpartition(":")
    return tag if name == IMAGE else None


def running_version(shell: Shell, stack: Stack) -> str | None:
    """What the stable replicas run, as a tag that will still mean the same image tomorrow.

    ``latest`` moves with every build, so "roll back to latest" would roll back to the new build. When that is what
    runs, its image gets a permanent name (``pinned-<image id>``) first; it is only an extra name for the same image,
    and never moves ``latest``."""
    tag = running_tag(shell, stack)
    if tag != "latest":
        return tag
    container = shell.run(stack.compose("ps", "-q", "api")).stdout.split()
    image = shell.run(["docker", "inspect", "-f", "{{.Image}}", container[0]]).stdout.strip()
    pinned = f"pinned-{image.removeprefix('sha256:')[:12]}"
    shell.run(["docker", "tag", image, f"{IMAGE}:{pinned}"], mutating=True)
    return pinned


def show_tags(shell: Shell, stack: Stack | None) -> None:
    current = running_tag(shell, stack) if stack else None
    canary = read_json(CANARY_PATH, {}).get("tag")
    images = local_images(shell)
    if not images:
        print(f"no {IMAGE} images on this machine")
    for image in images:
        marks = [
            m
            for m, on in (("running", image.tag == current), ("canary", image.tag == canary))
            if on
        ]
        print(f"{image.tag:<36} {image.image_id}  {image.created:<18} {' '.join(marks)}")


# ── deploy and rollback ──────────────────────────────────────────────────────


def release_env(tag: str) -> dict[str, str]:
    env = {"API_IMAGE_TAG": tag}
    canary = read_json(CANARY_PATH, {}).get("tag")
    if canary:
        env["CANARY_IMAGE_TAG"] = canary
    return env


def canary_overlays(stack: Stack) -> Stack:
    """The stack's compose files plus the canary's (and its monitoring overlay when monitoring runs)."""
    extra = [str(CANARY_OVERLAY)]
    if any(Path(f).name == MONITORING_OVERLAY for f in stack.files):
        extra.append(str(CANARY_MONITORING_OVERLAY))
    return Stack(stack.project, stack.workdir, stack.files, stack.env_file, extra)


def with_canary_overlays(stack: Stack) -> Stack:
    """While a canary exists every compose command must include its overlay, or the gateway would be recreated
    without it and the canary container would be left orphaned."""
    return canary_overlays(stack) if read_json(CANARY_PATH, {}) else stack


def gateway_url() -> str:
    return f"http://127.0.0.1:{os.getenv('GATEWAY_PORT', '8000')}/health"


def smoke(url: str, *, attempts: int = 20, delay: float = 3.0) -> bool:
    """The gateway answers (any status below 500: /health may report a degraded dependency with a 200)."""
    for _ in range(attempts):
        try:
            with urllib.request.urlopen(url, timeout=10) as response:
                return response.status < 500
        except urllib.error.HTTPError as exc:
            if exc.code < 500:
                return True
        except OSError:
            pass
        time.sleep(delay)
    return False


def apply_version(shell: Shell, stack: Stack, tag: str, *, check_smoke: bool = True) -> str | None:
    """Move the stack to ``tag``, one API replica at a time so the other keeps serving. Returns what failed."""
    stack = with_canary_overlays(stack)
    env = release_env(tag)
    for service in ROLLING_ORDER:
        print(f"-> {service} on {tag}")
        result = shell.run(
            stack.compose("up", "-d", "--no-deps", "--wait", "--wait-timeout", str(WAIT_TIMEOUT), service),
            env=env, mutating=True, stream=True,
        )  # fmt: skip
        if result.returncode != 0:
            return f"{service} did not become healthy on {tag}"
    print(f"-> everything else that runs {IMAGE} (relay, workers, gateway)")
    result = shell.run(
        stack.compose("up", "-d", "--wait", "--wait-timeout", str(WAIT_TIMEOUT * 2)),
        env=env, mutating=True, stream=True,
    )  # fmt: skip
    if result.returncode != 0:
        return f"the rest of the stack did not become healthy on {tag}"
    if check_smoke and not shell.dry_run and not smoke(gateway_url()):
        return f"the gateway did not answer {gateway_url()} after the deploy"
    return None


def deploy(shell: Shell, stack: Stack, tag: str, *, auto_rollback: bool = True) -> int:
    require_tag(shell, tag)
    previous = running_version(shell, stack)
    if previous == tag:
        print(f"{tag} is already running; nothing to do")
        return 0
    print(f"deploying {tag} (now running: {previous or 'unknown'})")
    failure = apply_version(shell, stack, tag)
    if failure is None:
        record("deploy", tag, previous)
        if shell.dry_run:
            print("dry run: nothing was changed")
        else:
            print(f"deployed {tag}. Back out with:  python scripts/release.py rollback")
        return 0
    print(f"FAILED: {failure}", file=sys.stderr)
    record("deploy-failed", tag, previous, reason=failure)
    if auto_rollback and previous and tag_exists(shell, previous):
        print(f"rolling back to {previous}", file=sys.stderr)
        again = apply_version(shell, stack, previous)
        record("auto-rollback", previous, tag, ok=again is None)
        print("rolled back" if again is None else f"rollback ALSO failed: {again}", file=sys.stderr)
    else:
        print(
            f"back out with:  python scripts/release.py rollback {previous or '<tag>'}",
            file=sys.stderr,
        )
    return 1


def previous_version(stack_tag: str | None) -> str | None:
    """The last version that ran before the current one, from the history."""
    for entry in reversed(read_json(HISTORY_PATH, [])):
        moved = entry["action"] in ("deploy", "rollback", "auto-rollback")
        if (
            moved
            and entry.get("previous")
            and entry["tag"] == stack_tag
            and entry["previous"] != stack_tag
        ):
            return entry["previous"]
    return None


def rollback(
    shell: Shell, stack: Stack, tag: str | None = None, *, move_latest: bool = True
) -> int:
    current = running_version(shell, stack)
    target = tag or previous_version(current)
    if not target:
        raise ReleaseError(
            "no earlier version is recorded: name one (`rollback <tag>`; see `tags`)"
        )
    require_tag(shell, target)
    print(f"rolling back {current or 'unknown'} -> {target}")
    failure = apply_version(shell, stack, target)
    if failure:
        record("rollback-failed", target, current, reason=failure)
        print(f"FAILED: {failure}", file=sys.stderr)
        return 1
    if move_latest:
        # A plain `docker compose up` deploys :latest: left on the bad build it would undo this rollback.
        shell.run(["docker", "tag", f"{IMAGE}:{target}", f"{IMAGE}:latest"], mutating=True)
        print(f":latest now points at {target}")
    record("rollback", target, current, moved_latest=move_latest)
    print("dry run: nothing was changed" if shell.dry_run else f"rolled back to {target}")
    return 0


def prune(shell: Shell, stack: Stack | None, *, keep: int, apply: bool) -> None:
    protected = {"latest"}
    if stack:
        protected.add(running_tag(shell, stack) or "")
    protected.add(read_json(CANARY_PATH, {}).get("tag") or "")
    versions = [i for i in local_images(shell) if i.tag not in protected]
    doomed = versions[keep:]  # docker lists newest first
    if not doomed:
        print("nothing to remove")
    for image in doomed:
        print(f"{'removing' if apply else 'would remove'} {IMAGE}:{image.tag} ({image.created})")
        if apply:
            shell.run(["docker", "rmi", f"{IMAGE}:{image.tag}"], mutating=True)
    if doomed and not apply:
        print("re-run with --apply to remove them")


# ── the canary ───────────────────────────────────────────────────────────────


def write_in_place(path: Path, text: str) -> None:
    """Write ``path`` keeping its inode, and make sure its modification time moves forward by at least a second.

    APISIX (standalone mode) tells a changed file from an unchanged one by comparing that time in whole seconds, so a
    second write within the same second as the first would never be noticed and the gateway would keep serving the old
    routes. The same inode matters because the gateway sees the file through a single-file bind mount."""
    before = int(path.stat().st_mtime) if path.exists() else None
    path.write_text(text)
    if before is not None and int(path.stat().st_mtime) <= before:
        os.utime(path, (before + 1, before + 1))


def write_gateway(percent: int | None) -> None:
    """Rewrite the generated gateway file in place (same file, so the container's bind mount keeps seeing it).
    ``None`` writes the original, with no canary node at all."""
    base = GATEWAY_BASE.read_text()
    text = base if percent is None else with_canary(base, percent)  # validated even in a dry run
    if not _dry_run:
        write_in_place(GATEWAY_CANARY, text)


def canary_healthy(shell: Shell, stack: Stack) -> bool:
    container = shell.run(
        with_canary_overlays(stack).compose("ps", "-q", "api-canary")
    ).stdout.split()
    if not container:
        return False
    health = shell.run(
        ["docker", "inspect", "-f", "{{.State.Health.Status}}", container[0]]
    ).stdout.strip()
    return health == "healthy"


def canary_start(shell: Shell, stack: Stack, tag: str, percent: int) -> int:
    require_tag(shell, tag)
    if read_json(CANARY_PATH, {}):
        raise ReleaseError("a canary is already running: `canary promote` or `canary abort` first")
    stable = running_tag(shell, stack)
    if stable == tag:
        raise ReleaseError(
            f"{tag} is what the stable replicas already run: a canary needs a different version"
        )
    state = {"tag": tag, "percent": 0, "stable": stable}
    write_gateway(0)
    write_json(CANARY_PATH, state)
    covered = canary_overlays(stack)
    env = {**release_env(stable or "latest"), "CANARY_IMAGE_TAG": tag}
    # The replica first, the gateway after: a gateway that looks for a name that does not exist yet can remember
    # the failure for a while and then be slow to see the canary once it is there.
    print(f"starting api-canary on {tag} (stable: {stable or 'unknown'})")
    result = shell.run(
        covered.compose("up", "-d", "--no-deps", "--wait", "--wait-timeout", str(WAIT_TIMEOUT), "api-canary"),
        env=env, mutating=True, stream=True,
    )  # fmt: skip
    if result.returncode == 0:
        print("pointing the gateway at it (it restarts once to mount its new file)")
        result = shell.run(
            covered.compose("up", "-d", "--no-deps", "--wait", "--wait-timeout", str(WAIT_TIMEOUT), "apisix"),
            env=env, mutating=True, stream=True,
        )  # fmt: skip
    if result.returncode != 0:
        print("FAILED: the canary did not come up healthy; removing it", file=sys.stderr)
        canary_abort(shell, stack)
        return 1
    record("canary-start", tag, stable)
    return canary_set(shell, stack, percent, state)


def canary_set(
    shell: Shell, stack: Stack, percent: int, state: dict[str, Any] | None = None
) -> int:
    state = state or read_json(CANARY_PATH, {})
    if not state:
        raise ReleaseError("no canary is running: `canary start <tag>` first")
    if percent > 0 and not shell.dry_run and not canary_healthy(shell, stack):
        raise ReleaseError(
            "the canary replica is not healthy: refusing to send it traffic. A replica the gateway cannot "
            "resolve slows requests down rather than failing them cleanly. Look at "
            "`docker compose logs api-canary`, then `canary abort`."
        )
    write_gateway(percent)
    write_json(CANARY_PATH, {**state, "percent": percent})
    record("canary-set", state["tag"], state.get("stable"), percent=percent)
    print(
        f"the canary ({state['tag']}) {'would get' if shell.dry_run else 'now gets'} {percent}% of requests"
    )
    if not shell.dry_run:
        # The gateway reads the file within a second, but counts a node healthy only after its own health check
        # (every 2 s, twice): sampling sooner understates the share.
        time.sleep(10)
        sample(percent)
    return 0


def sample(expected: int) -> dict[str, int]:
    """Send requests through the gateway and count who answered (the X-Served-By header)."""

    def one(_: int) -> str:
        try:
            with urllib.request.urlopen(gateway_url(), timeout=15) as response:
                return response.headers.get("X-Served-By", "?")
        except urllib.error.HTTPError as exc:
            return exc.headers.get("X-Served-By", f"http {exc.code}")
        except OSError:
            return "unreachable"

    with ThreadPoolExecutor(max_workers=8) as pool:
        answers = list(pool.map(one, range(SAMPLE_REQUESTS)))
    counts = {name: answers.count(name) for name in sorted(set(answers))}
    canary = counts.get("api-canary", 0)
    print(
        f"sampled {SAMPLE_REQUESTS} requests: {counts}; canary {100 * canary // SAMPLE_REQUESTS}% "
        f"(asked for {expected}%; a small sample is only a rough check)"
    )
    return counts


def error_ratios(url: str) -> dict[str, float] | None:
    query = (
        'sum by (replica) (rate(http_requests_total{status=~"5.."}[5m])) '
        "/ sum by (replica) (rate(http_requests_total[5m]))"
    )
    try:
        with urllib.request.urlopen(
            f"{url}/api/v1/query?query={urllib.request.quote(query)}", timeout=5
        ) as r:
            data = json.load(r)["data"]["result"]
    except (OSError, ValueError, KeyError):
        return None
    return {row["metric"].get("replica", "?"): float(row["value"][1]) for row in data}


def canary_status() -> None:
    state = read_json(CANARY_PATH, {})
    if not state:
        print("no canary is running")
        return
    print(
        f"canary: {state['tag']} at {state['percent']}% (stable: {state.get('stable') or 'unknown'})"
    )
    sample(state["percent"])
    ratios = error_ratios(os.getenv("PROMETHEUS_URL", "http://127.0.0.1:9090"))
    if ratios is None:
        print(
            "5xx ratio per replica (5 min): Prometheus not reachable here; see the API dashboard, replica filter"
        )
    else:
        for replica, ratio in sorted(ratios.items()):
            print(f"  {replica:<12} {ratio:.2%} of requests were 5xx")


def canary_abort(shell: Shell, stack: Stack) -> int:
    state = read_json(CANARY_PATH, {})
    if state:
        # The node leaves the gateway's file first and the replica goes after: a replica that disappears while the
        # gateway still lists it makes requests that pick it slow.
        write_gateway(None)
        time.sleep(0 if shell.dry_run else 4)
    covered = with_canary_overlays(stack)
    env = release_env(state.get("stable") or "latest")
    shell.run(covered.compose("rm", "-sf", "api-canary"), env=env, mutating=True)
    if not _dry_run:
        CANARY_PATH.unlink(missing_ok=True)
    # The gateway goes back to its own file (one more restart).
    shell.run(
        stack.compose("up", "-d", "--no-deps", "--wait", "--wait-timeout", str(WAIT_TIMEOUT), "apisix"),
        env=env, mutating=True, stream=True,
    )  # fmt: skip
    if not _dry_run:
        GATEWAY_CANARY.unlink(missing_ok=True)
    record("canary-abort", state.get("tag"), state.get("stable"))
    print("canary removed; the stable replicas serve everything")
    return 0


def canary_promote(shell: Shell, stack: Stack) -> int:
    state = read_json(CANARY_PATH, {})
    if not state:
        raise ReleaseError("no canary is running: nothing to promote")
    tag = state["tag"]
    print(
        f"promoting {tag}: the stable replicas move to it one at a time while the canary keeps serving"
    )
    failure = apply_version(shell, stack, tag)
    if failure:
        print(
            f"FAILED: {failure}; the canary is left in place (`canary abort` removes it)",
            file=sys.stderr,
        )
        record("promote-failed", tag, state.get("stable"), reason=failure)
        return 1
    record("promote", tag, state.get("stable"))
    canary_abort(shell, stack)
    return 0


# ── command line ─────────────────────────────────────────────────────────────


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--project", help="compose project name (when several stacks run an `api` service)"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="print what would change, change nothing"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("build", help="build ai-engineer-api-local:<git sha>")
    p.add_argument("--no-latest", action="store_true", help="do not also move :latest")
    sub.add_parser("tags", help="list the images and which one runs")
    p = sub.add_parser("deploy", help="roll a version out: api, api-2, then the rest")
    p.add_argument("tag")
    p.add_argument("--no-auto-rollback", action="store_true")
    p = sub.add_parser("rollback", help="back to the previous (or a named) version")
    p.add_argument("tag", nargs="?")
    p.add_argument(
        "--keep-latest",
        action="store_true",
        help="do not move :latest to the version rolled back to",
    )
    p = sub.add_parser("prune", help="remove old images (never the running, canary or latest one)")
    p.add_argument("--keep", type=int, default=5)
    p.add_argument("--apply", action="store_true")
    canary = sub.add_parser("canary", help="run a new version beside the stable replicas")
    csub = canary.add_subparsers(dest="canary_command", required=True)
    p = csub.add_parser("start")
    p.add_argument("tag")
    p.add_argument("--percent", type=int, default=0)
    p = csub.add_parser("set")
    p.add_argument("percent", type=int)
    csub.add_parser("status")
    csub.add_parser("promote")
    csub.add_parser("abort")
    return parser


def main(argv: list[str] | None = None, shell: Shell | None = None) -> int:
    global _dry_run
    args = build_parser().parse_args(argv)
    _dry_run = args.dry_run
    shell = shell or Shell(dry_run=args.dry_run)
    try:
        if args.command == "build":
            build(shell, latest=not args.no_latest)
            return 0
        if args.command == "tags":
            try:
                stack: Stack | None = detect_stack(shell, args.project)
            except ReleaseError:
                stack = None
            show_tags(shell, stack)
            return 0
        if args.command == "prune":
            try:
                pruned_stack: Stack | None = detect_stack(shell, args.project)
            except ReleaseError:
                pruned_stack = None
            prune(shell, pruned_stack, keep=args.keep, apply=args.apply)
            return 0
        stack = detect_stack(shell, args.project)
        if args.command == "deploy":
            return deploy(shell, stack, args.tag, auto_rollback=not args.no_auto_rollback)
        if args.command == "rollback":
            return rollback(shell, stack, args.tag, move_latest=not args.keep_latest)
        if args.canary_command == "start":
            return canary_start(shell, stack, args.tag, args.percent)
        if args.canary_command == "set":
            return canary_set(shell, stack, args.percent)
        if args.canary_command == "status":
            canary_status()
            return 0
        if args.canary_command == "promote":
            return canary_promote(shell, stack)
        return canary_abort(shell, stack)
    except ReleaseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
