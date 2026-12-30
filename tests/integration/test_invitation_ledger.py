"""The record of sent invitations, on a real PostgreSQL."""

from __future__ import annotations

import uuid

import pytest

from ai_engineer_lab.persistence.invitation_ledger import postgres_invitation_ledger

pytestmark = pytest.mark.integration

psycopg = pytest.importorskip("psycopg")


@pytest.fixture
def dsn(it_postgres):
    from psycopg.conninfo import make_conninfo

    name = f"inv_it_{uuid.uuid4().hex[:10]}"
    try:
        admin = psycopg.connect(it_postgres, autocommit=True, connect_timeout=3)
    except Exception as exc:
        pytest.skip(f"disposable postgres unreachable ({type(exc).__name__})")
    with admin:
        admin.execute(f'CREATE DATABASE "{name}"')
        try:
            yield make_conninfo(it_postgres, dbname=name)
        finally:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def test_roles_are_remembered_per_organization_and_recording_twice_changes_nothing(dsn) -> None:
    with postgres_invitation_ledger("org_a", conn_string=dsn) as ledger:
        ledger.record("invitation_1", "A@Acme.io", "admin", "u1")
        ledger.record("invitation_2", "b@acme.io", "member", "u1")
        ledger.record(
            "invitation_1", "a@acme.io", "member", "u2"
        )  # a retry never rewrites what was sent
        assert ledger.roles(["invitation_1", "invitation_2", "invitation_x"]) == {
            "invitation_1": "admin",
            "invitation_2": "member",
        }
        assert ledger.roles([]) == {}
    with postgres_invitation_ledger("org_b", conn_string=dsn) as other:
        assert other.roles(["invitation_1"]) == {}  # another organization sees none of it
