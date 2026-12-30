"""The canary at a real APISIX gateway (docker/apisix/apisix.yaml as the project ships it, rewritten by
scripts/release.py), with three stand-in replicas.

What the unit tests cannot show: that the weights really split traffic by the share asked for, that rewriting the
file in place is picked up by a running gateway without a restart, that weight 0 sends nothing, and that taking the
canary out of the file lets it be stopped without slowing anyone down.

Disposable: its own Docker network and containers (named canary-it-*), a free loopback port, nothing of the real
stack is touched. Needs the Docker CLI and two images that already exist locally (no pulls): the APISIX image of the
real stack and the chaos test image (for Python); each test skips when they are missing."""

from __future__ import annotations

import os
import subprocess
import textwrap
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import scripts.release as release

pytestmark = pytest.mark.integration

APISIX_IMAGE = f"apache/apisix:{os.getenv('APISIX_VERSION', '3.19.0-debian')}"
STUB_IMAGE = os.getenv("CHAOS_IMAGE", "ai-engineer-chaos:test")
CONFIG = Path(release.DOCKER_DIR / "apisix" / "config.yaml")

STUB = textwrap.dedent(
    """
    import os
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("X-Served-By", os.environ["STUB_NAME"])
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")
        do_POST = do_GET
        def log_message(self, *args):
            pass

    ThreadingHTTPServer(("0.0.0.0", 8001), Handler).serve_forever()
    """
)


def docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(["docker", *args], capture_output=True, text=True)
    if check and result.returncode != 0:
        raise AssertionError(f"docker {' '.join(args)}: {result.stderr}")
    return result


def relaxed(gateway: str) -> str:
    """The shipped gateway file with its request limits lifted, and nothing else changed.

    The canary only touches the API upstream's nodes. The limits (600 requests a minute per address, 5 a second on
    the default route) are orthogonal, and would answer 429 to the bursts a test needs to measure a share."""
    changed = gateway.replace("count: 600", "count: 1000000").replace("rate: 5\n", "rate: 100000\n")
    assert changed.count("rate: 100000") == 1 and "count: 1000000" in changed, (
        "the file's limits changed: update this"
    )
    return changed.replace("burst: 10\n", "burst: 100000\n")


class Rig:
    def __init__(self, tmp_path: Path) -> None:
        self.id = uuid.uuid4().hex[:8]
        self.network = f"canary-it-{self.id}"
        self.port = 0  # chosen by Docker when the gateway starts: no gap between picking a port and binding it
        self.gateway_file = tmp_path / "apisix.yaml"
        self.stub_file = tmp_path / "stub.py"
        self.stub_file.write_text(STUB)
        self.containers: list[str] = []

    def stub(self, alias: str) -> str:
        name = f"{self.network}-{alias}"
        self.containers.append(
            name
        )  # registered first: a start that fails half way is still cleaned up
        docker(
            "run", "-d", "--name", name, "--network", self.network, "--network-alias", alias,
            "-e", f"STUB_NAME={alias}", "-v", f"{self.stub_file}:/stub.py:ro", STUB_IMAGE, "python", "/stub.py",
        )  # fmt: skip
        return name

    def gateway(self) -> None:
        name = f"{self.network}-gateway"
        self.containers.append(name)
        docker(
            "run", "-d", "--name", name, "--network", self.network, "-p", "127.0.0.1::9080",
            "-v", f"{CONFIG}:/usr/local/apisix/conf/config.yaml:ro",
            "-v", f"{self.gateway_file}:/usr/local/apisix/conf/apisix.yaml:ro", APISIX_IMAGE,
        )  # fmt: skip
        self.port = int(docker("port", name, "9080/tcp").stdout.split()[0].rsplit(":", 1)[1])
        self.wait_until(
            lambda: self.one() in {"api", "api-2", "api-canary"}, 60, "the gateway to answer"
        )

    def set_share(self, percent: int | None) -> None:
        base = relaxed(release.GATEWAY_BASE.read_text())
        # As the release tool writes it: in place, and with a modification time that always moves on.
        release.write_in_place(
            self.gateway_file, base if percent is None else release.with_canary(base, percent)
        )

    def one(self) -> str:
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{self.port}/anything", timeout=10
            ) as response:
                return response.headers.get("X-Served-By", "?")
        except urllib.error.HTTPError as exc:
            return exc.headers.get("X-Served-By", f"http {exc.code}")
        except (urllib.error.URLError, OSError):
            return "unreachable"

    def timed(self) -> tuple[str, float]:
        started = time.perf_counter()
        return self.one(), time.perf_counter() - started

    def count(self, requests: int) -> Counter[str]:
        with ThreadPoolExecutor(max_workers=8) as pool:
            return Counter(pool.map(lambda _: self.one(), range(requests)))

    def wait_until(self, check, seconds: float, what: str) -> float:
        started = time.monotonic()
        while time.monotonic() - started < seconds:
            if check():
                return time.monotonic() - started
            time.sleep(0.5)
        raise AssertionError(f"timed out after {seconds:.0f}s waiting for {what}")

    def close(self) -> None:
        for name in self.containers:
            docker("rm", "-f", name, check=False)
        docker("network", "rm", self.network, check=False)


@pytest.fixture
def rig(tmp_path):
    for image in (APISIX_IMAGE, STUB_IMAGE):
        if (
            subprocess.run(["docker", "image", "inspect", image], capture_output=True).returncode
            != 0
        ):
            pytest.skip(f"image {image} is not on this machine")
    rig = Rig(tmp_path)
    docker("network", "create", rig.network)
    try:
        for alias in ("api", "api-2", "api-canary"):
            rig.stub(alias)
        rig.set_share(0)
        rig.gateway()
        yield rig
    finally:
        rig.close()


def test_the_share_asked_for_is_the_share_served_and_a_new_share_is_picked_up_without_a_restart(
    rig,
) -> None:
    assert set(rig.count(60)) <= {"api", "api-2"}, "at 0% nothing reaches the canary"

    rig.set_share(50)
    took = rig.wait_until(
        lambda: rig.count(16).get("api-canary", 0) > 0, 30, "the gateway to start using the canary"
    )
    served = rig.count(200)
    assert 0.35 <= served["api-canary"] / 200 <= 0.65, served
    assert took < 30, "a ramp-up takes effect within seconds, in a running gateway"

    rig.set_share(10)
    rig.wait_until(
        lambda: rig.count(60)["api-canary"] <= 14, 30, "the share to fall to about a tenth"
    )
    served = rig.count(300)
    assert 0.02 <= served["api-canary"] / 300 <= 0.22, served
    assert served["api"] > 0 and served["api-2"] > 0, (
        "both stable replicas keep their equal halves of the rest"
    )

    rig.set_share(0)
    rig.wait_until(
        lambda: rig.count(40)["api-canary"] == 0, 30, "the canary to stop receiving requests"
    )
    assert rig.count(100)["api-canary"] == 0, (
        "weight 0 is no traffic, with the replica still running"
    )


def test_with_the_canary_taken_out_of_the_file_it_can_be_stopped_without_slowing_anyone(
    rig,
) -> None:
    rig.set_share(50)
    rig.wait_until(lambda: rig.count(16).get("api-canary", 0) > 0, 30, "the canary to take traffic")

    rig.set_share(None)  # what `canary abort` writes first
    rig.wait_until(
        lambda: rig.count(40).get("api-canary", 0) == 0, 30, "the canary to leave the rotation"
    )
    docker("stop", f"{rig.network}-api-canary")
    time.sleep(15)  # longer than the gateway's DNS cache

    answers = [rig.timed() for _ in range(40)]
    assert {who for who, _ in answers} <= {"api", "api-2"}
    assert max(seconds for _, seconds in answers) < 2.0, (
        "no request waits on a name that no longer resolves"
    )


def test_a_gateway_started_with_the_canary_already_in_its_file_serves_it(rig) -> None:
    rig.set_share(30)
    docker("rm", "-f", f"{rig.network}-gateway")
    rig.containers.remove(f"{rig.network}-gateway")

    rig.gateway()

    rig.wait_until(
        lambda: rig.count(20).get("api-canary", 0) > 0,
        40,
        "the canary to be served after a restart",
    )
