"""The release configuration: that no service can ignore the image tag a release picks, and that the canary overlay is
the safe shape (never built, never defaulted to the stable version, never creating a directory where a file belongs)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import scripts.release as release
import yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
DOCKER = ROOT / "docker"


class Loader(yaml.SafeLoader):
    """Compose files may use YAML tags that plain PyYAML does not know (``!reset``)."""


Loader.add_constructor("!reset", lambda loader, node: "<reset>")


def load(name: str) -> dict:
    return yaml.load((DOCKER / name).read_text(), Loader=Loader)


# ── nothing may pin the image ────────────────────────────────────────────────


def test_no_compose_file_pins_the_api_image_to_latest() -> None:
    """A hard-coded `:latest` would keep running the old image after `release.py deploy` or `rollback`."""
    for path in DOCKER.glob("docker-compose*.yml"):
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            for match in re.finditer(r"ai-engineer-api-local:([^\s}\"']*)", line):
                assert match.group(1).startswith(("${API_IMAGE_TAG", "${CANARY_IMAGE_TAG:?")), (
                    f"{path.name}:{number} pins {match.group(0)}"
                )


def test_every_service_that_runs_the_api_image_follows_the_selected_tag() -> None:
    expected = "ai-engineer-api-local:${API_IMAGE_TAG:-latest}"
    assert load("docker-compose.mlflow.yml")["x-api-service"]["image"] == expected
    for name in ("docker-compose.messaging.yml", "docker-compose.storage.yml"):
        text = (DOCKER / name).read_text()
        images = re.findall(r"image: (\$\{JOBS_IMAGE[^\n]*)", text)
        assert images, name
        assert all(image == "${JOBS_IMAGE:-" + expected + "}" for image in images), (name, images)


# ── the canary overlay ───────────────────────────────────────────────────────


def test_the_canary_is_the_api_service_on_a_tag_that_must_be_given_and_is_never_built() -> None:
    canary = load("docker-compose.canary.yml")["services"]["api-canary"]

    assert canary["extends"] == {"file": "docker-compose.mlflow.yml", "service": "api"}
    assert canary["image"].startswith("ai-engineer-api-local:${CANARY_IMAGE_TAG:?"), (
        "no default: never the stable version"
    )
    assert canary["build"] == "<reset>" and canary["pull_policy"] == "never"
    assert canary["environment"] == {"API_INSTANCE_NAME": "api-canary"}
    assert "ports" not in canary, "reachable only through the gateway"


def test_the_gateway_reads_the_generated_file_and_a_missing_file_is_an_error_not_a_directory() -> (
    None
):
    volumes = load("docker-compose.canary.yml")["services"]["apisix"]["volumes"]
    by_target = {volume["target"]: volume for volume in volumes}

    mounted = by_target["/usr/local/apisix/conf/apisix.yaml"]
    assert mounted["source"] == "./apisix/apisix.canary.yaml" and mounted["bind"] == {
        "create_host_path": False
    }
    assert (
        mounted["read_only"] is True
        and by_target["/usr/local/apisix/conf/config.yaml"]["read_only"] is True
    )
    assert release.GATEWAY_CANARY == DOCKER / "apisix" / "apisix.canary.yaml"


def test_the_generated_files_and_the_release_history_are_not_committed() -> None:
    ignored = (ROOT / ".gitignore").read_text().splitlines()

    assert "docker/apisix/apisix.canary.yaml" in ignored and ".release/" in ignored


def test_prometheus_scrapes_the_canary_as_a_replica_only_when_both_overlays_are_on() -> None:
    mounts = load("docker-compose.canary-monitoring.yml")["services"]["prometheus"]["volumes"]
    scrape = yaml.safe_load((DOCKER / "prometheus" / "scrape.d" / "canary.yml").read_text())

    assert mounts == ["./prometheus/scrape.d/canary.yml:/etc/prometheus/scrape.d/canary.yml:ro"]
    [job] = scrape["scrape_configs"]
    assert job["job_name"] == "api-canary" and job["dns_sd_configs"][0]["names"] == ["api-canary"]
    assert job["dns_sd_configs"][0]["port"] == 8001
    assert {"target_label": "replica", "replacement": "api-canary"} in job["relabel_configs"]
    main = yaml.safe_load((DOCKER / "prometheus" / "prometheus.yml").read_text())
    assert "api-canary" not in [j["job_name"] for j in main["scrape_configs"]], (
        "not scraped when there is no canary"
    )


def test_the_release_tool_knows_the_overlay_files_and_they_exist() -> None:
    assert release.CANARY_OVERLAY.exists() and release.CANARY_MONITORING_OVERLAY.exists()
    assert (
        release.MONITORING_OVERLAY == "docker-compose.monitoring.yml"
        and (DOCKER / release.MONITORING_OVERLAY).exists()
    )
    assert release.ROLLING_ORDER == ("api", "api-2"), (
        "the two stable replicas, which compose names `api` and `api-2`"
    )
    assert {"api", "api-2"} <= set(load("docker-compose.mlflow.yml")["services"])
