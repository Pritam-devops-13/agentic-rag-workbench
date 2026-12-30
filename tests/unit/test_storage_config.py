"""Guards on the storage overlay (docker/docker-compose.storage.yml and its connector to the messaging overlay)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from ai_engineer_lab.core.config import Settings

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
STORAGE = ROOT / "docker" / "docker-compose.storage.yml"
CONNECTOR = ROOT / "docker" / "docker-compose.storage-messaging.yml"
KEYS = (
    "SEAWEEDFS_ADMIN_ACCESS_KEY",
    "SEAWEEDFS_ADMIN_SECRET_KEY",
    "DOCUMENT_STORAGE_ACCESS_KEY",
    "DOCUMENT_STORAGE_SECRET_KEY",
)


@pytest.fixture(scope="module")
def storage() -> dict:
    return yaml.safe_load(STORAGE.read_text())


def test_seaweedfs_is_pinned_to_the_version_the_design_was_measured_on(storage) -> None:
    image = storage["services"]["seaweedfs"]["image"]
    assert re.fullmatch(r"chrislusf/seaweedfs:\d+\.\d+", image), image


def test_nothing_of_the_store_is_published_on_the_host(storage) -> None:
    for name in ("seaweedfs", "storage-setup"):
        assert "ports" not in storage["services"][name], name


@pytest.mark.parametrize("path", [STORAGE, CONNECTOR], ids=lambda p: p.name)
def test_every_key_is_required_and_has_no_default(path) -> None:
    text = path.read_text()
    for key in KEYS:
        for use in re.findall(r"\$\{" + key + r"([^}]*)\}", text):
            assert use.startswith(":?"), f"{path.name}: ${{{key}{use}}} must fail when unset"


def test_keys_never_reach_disk_and_must_be_hex(storage) -> None:
    seaweed = storage["services"]["seaweedfs"]
    script = "\n".join(seaweed["entrypoint"])
    assert "/run/seaweedfs/s3.json" in script and any(
        "/run/seaweedfs" in t for t in seaweed["tmpfs"]
    )
    assert "[!0-9a-f]" in script, "keys are written into JSON: refuse anything but hex"
    assert "umask 077" in script


def test_the_app_identity_is_limited_to_its_bucket(storage) -> None:
    script = "\n".join(storage["services"]["seaweedfs"]["entrypoint"])
    app = script[script.index('"name": "app"') :]
    assert (
        '"Read:$$DOCUMENT_STORAGE_BUCKET", "Write:$$DOCUMENT_STORAGE_BUCKET", "List:$$DOCUMENT_STORAGE_BUCKET"'
        in app
    )
    assert "Admin" not in app


@pytest.mark.parametrize("name", ["seaweedfs", "storage-setup"])
def test_containers_run_without_capabilities(storage, name) -> None:
    service = storage["services"][name]
    assert service["cap_drop"] == ["ALL"] and "no-new-privileges:true" in service["security_opt"]


def test_the_api_starts_only_once_storage_is_proven(storage) -> None:
    for name in ("api", "api-2"):
        assert storage["services"][name]["depends_on"]["storage-setup"]["condition"] == (
            "service_completed_successfully"
        )
    connector = yaml.safe_load(CONNECTOR.read_text())
    assert set(connector["services"]) == {"worker-interactive", "worker-batch"}, (
        "only the workers that ingest documents need storage"
    )


def test_the_overlay_switches_storage_on_and_the_application_default_is_off(storage) -> None:
    assert storage["services"]["api"]["environment"]["DOCUMENT_STORAGE_ENABLED"] == "true"
    assert Settings(_env_file=None).document_storage_enabled is False
    assert Settings(_env_file=None).rag_auto_publish is True, (
        "today's behaviour: an upload is searchable at once"
    )


def test_env_example_documents_every_key_without_a_value() -> None:
    example = (ROOT / ".env.example").read_text()
    for key in KEYS:
        assert re.search(rf"^#?\s*{key}=\s*$", example, re.M), key


def test_seaweedfs_runs_as_its_own_unprivileged_user(storage) -> None:
    """With every capability dropped, root could not even write /data (owned by uid 1000 in the image): run as
    that user instead, and own the tmpfs that holds the identities file."""
    seaweed = storage["services"]["seaweedfs"]
    assert seaweed["user"] == "1000:1000"
    assert any("uid=1000" in t and "mode=0700" in t for t in seaweed["tmpfs"])
