"""Sharing is wired in at start-up only when asked for, and unwired at shutdown."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

import ai_engineer_lab.api.main as main
from ai_engineer_lab.authz import RoleBackend, get_backend, set_backend
from ai_engineer_lab.authz.conversation_backend import ConversationBackend

pytestmark = pytest.mark.unit


class FakeAuth:
    def __init__(self, settings) -> None:
        self.client = SimpleNamespace(
            authorization=SimpleNamespace(), user_management=SimpleNamespace()
        )
        self.store = SimpleNamespace(setup=self._setup)
        self.closed = False

    async def _setup(self) -> None:
        return None

    async def close(self) -> None:
        self.closed = True


def settings(sharing: bool, auth: bool = True, key: str | None = "sk_test_key"):
    return SimpleNamespace(
        schema_warmup_on_startup=False,
        auth_enabled=auth,
        conversation_sharing_enabled=sharing,
        workspaces_enabled=False,
        workos_authz_timeout_seconds=1.0,
        workos_api_key=SecretStr(key) if key else None,
    )


@pytest.fixture(autouse=True)
def _restore():
    yield
    set_backend(RoleBackend())


def test_sharing_on_installs_the_conversation_backend_and_shutdown_removes_it(monkeypatch) -> None:
    monkeypatch.setattr(main, "get_settings", lambda: settings(sharing=True))
    monkeypatch.setattr(main, "AuthService", FakeAuth)
    with TestClient(main.app):
        assert isinstance(get_backend(), ConversationBackend)
        assert main.app.state.conversation_access is not None
        assert main.app.state.org_directory is not None
        assert main.app.state.access_model is not None
        assert main.app.state.org_groups is not None
        assert (
            main.app.state.conversation_access._http is not None
        )  # sharing can look through groups
    assert isinstance(get_backend(), RoleBackend)
    assert main.app.state.conversation_access is None
    assert main.app.state.access_model is None
    assert main.app.state.org_groups is None


def test_sharing_off_keeps_the_role_backend_but_still_offers_the_people_list(monkeypatch) -> None:
    monkeypatch.setattr(main, "get_settings", lambda: settings(sharing=False))
    monkeypatch.setattr(main, "AuthService", FakeAuth)
    with TestClient(main.app):
        assert isinstance(get_backend(), RoleBackend)
        assert main.app.state.conversation_access is None
        assert main.app.state.org_directory is not None
        assert main.app.state.access_model is not None


def test_without_authentication_nothing_is_wired_even_if_sharing_is_switched_on(
    monkeypatch,
) -> None:
    monkeypatch.setattr(main, "get_settings", lambda: settings(sharing=True, auth=False))
    with TestClient(main.app):
        assert isinstance(get_backend(), RoleBackend)
        assert main.app.state.conversation_access is None
        assert main.app.state.org_directory is None
        assert main.app.state.access_model is None


def test_groups_are_off_without_a_workos_key_but_everything_else_still_starts(monkeypatch) -> None:
    monkeypatch.setattr(main, "get_settings", lambda: settings(sharing=True, key=None))
    monkeypatch.setattr(main, "AuthService", FakeAuth)
    with TestClient(main.app):
        assert main.app.state.org_groups is None
        assert main.app.state.org_directory is not None
        assert main.app.state.conversation_access._http is None


def test_the_groups_client_is_closed_at_shutdown(monkeypatch) -> None:
    closed: list[bool] = []

    class Spy(main.WorkOSHttp):
        async def close(self) -> None:
            closed.append(True)
            await super().close()

    monkeypatch.setattr(main, "get_settings", lambda: settings(sharing=True))
    monkeypatch.setattr(main, "AuthService", FakeAuth)
    monkeypatch.setattr(main, "WorkOSHttp", Spy)
    with TestClient(main.app):
        assert closed == []
    assert closed == [True]
