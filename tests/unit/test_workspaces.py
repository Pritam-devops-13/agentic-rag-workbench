from __future__ import annotations

import re

import pytest

from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.tracking import workspaces


def test_workspace_name_is_readable_normalized_workos_organization_id() -> None:
    name = workspaces.tenant_workspace_name("org_01SECRET")

    assert name == "org-01secret"
    assert re.fullmatch(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?", name)
    assert len(name) <= 63


def test_workspace_name_rejects_non_workos_tenant_id() -> None:
    with pytest.raises(ValueError, match="WorkOS organization ID"):
        workspaces.tenant_workspace_name("customer_123")


def test_ensure_workspace_creates_it_once(monkeypatch) -> None:
    workspaces._known_workspaces.clear()
    created: list[tuple[str, str]] = []
    monkeypatch.setattr(workspaces.mlflow, "set_tracking_uri", lambda uri: None)
    monkeypatch.setattr(workspaces.mlflow, "list_workspaces", lambda: [])
    monkeypatch.setattr(
        workspaces.mlflow,
        "create_workspace",
        lambda name, description: created.append((name, description)),
    )
    settings = Settings(_env_file=None, mlflow_tracking_uri="http://mlflow:5000")

    first = workspaces.ensure_tenant_workspace(settings, "org_1")
    second = workspaces.ensure_tenant_workspace(settings, "org_1")

    assert first == second
    assert created == [(first, "Application-managed workspace for WorkOS organization org_1")]


# ── the workspace is held by the calling context only ────────────────────────


@pytest.fixture
def clean_workspace_state(monkeypatch):
    import os

    from mlflow.utils.workspace_context import get_request_workspace

    monkeypatch.delenv("MLFLOW_WORKSPACE", raising=False)
    monkeypatch.setattr(
        workspaces,
        "ensure_tenant_workspace",
        lambda settings, tenant_id: tenant_id.lower().replace("_", "-"),
    )
    assert get_request_workspace() is None
    yield os
    monkeypatch.delenv("MLFLOW_WORKSPACE", raising=False)


def test_mlflow_sees_the_organizations_workspace_inside_the_block_and_none_after(
    clean_workspace_state,
) -> None:
    from mlflow.utils.workspace_context import get_request_workspace

    with workspaces.tenant_mlflow_workspace(None, "ORG_A") as workspace:
        assert workspace == "org-a"
        assert get_request_workspace() == "org-a"

    assert get_request_workspace() is None


def test_the_process_wide_variable_is_never_touched(clean_workspace_state) -> None:
    os = clean_workspace_state

    with workspaces.tenant_mlflow_workspace(None, "ORG_A"):
        assert os.environ.get("MLFLOW_WORKSPACE") is None  # other threads must not inherit it

    assert os.environ.get("MLFLOW_WORKSPACE") is None


def test_overlapping_organizations_do_not_leak_a_workspace_into_the_process(
    clean_workspace_state,
) -> None:
    # MLflow's own WorkspaceContext restores a process-wide variable on exit, so when two
    # requests finish in the opposite order it is left holding the earlier organization.
    # Anything in the process without a workspace of its own (/health) would then run there.
    import threading
    import time

    from mlflow.utils.workspace_context import get_request_workspace

    os = clean_workspace_state
    seen: dict[str, str | None] = {}

    def request(tenant: str, enter_after: float, hold: float) -> None:
        time.sleep(enter_after)
        with workspaces.tenant_mlflow_workspace(None, tenant):
            time.sleep(hold)
            seen[tenant] = get_request_workspace()

    first = threading.Thread(target=request, args=("ORG_A", 0.0, 0.3))  # enters first, leaves first
    second = threading.Thread(target=request, args=("ORG_B", 0.1, 0.5))  # leaves last
    first.start()
    second.start()
    first.join()
    second.join()

    assert seen == {"ORG_A": "org-a", "ORG_B": "org-b"}  # each kept its own organization
    assert os.environ.get("MLFLOW_WORKSPACE") is None
    assert get_request_workspace() is None  # nothing left behind for the next request


def test_a_failing_block_still_releases_the_workspace(clean_workspace_state) -> None:
    from mlflow.utils.workspace_context import get_request_workspace

    with pytest.raises(ValueError), workspaces.tenant_mlflow_workspace(None, "ORG_A"):
        raise ValueError("boom")

    assert get_request_workspace() is None
