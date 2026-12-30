"""Opt-in real PostgreSQL check; an isolated schema is rolled back in full."""

from __future__ import annotations

import os
import uuid
from contextlib import asynccontextmanager

import pytest
from ai_engineer_lab.authentication.repository import UserStore, token_hash
from psycopg import sql

from ai_engineer_lab.core.config import get_settings

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
    pytest.mark.skipif(
        os.getenv("RUN_AUTH_POSTGRES_TESTS") != "1", reason="Opt-in PostgreSQL test"
    ),
]


async def test_startup_upsert_sessions_and_tenant_uniqueness(monkeypatch):
    store = UserStore(get_settings())
    async with store.connection() as conn, conn.transaction(force_rollback=True):
        schema = sql.Identifier(f"auth_test_{uuid.uuid4().hex}")
        await conn.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        await conn.execute(sql.SQL("SET LOCAL search_path TO {}").format(schema))

        @asynccontextmanager
        async def connection():
            yield conn

        monkeypatch.setattr(store, "connection", connection)
        await store.setup()
        await store.setup()
        user = {
            "first_name": "Ada",
            "last_name": "Lovelace",
            "email": "ada@example.com",
            "workos_id": "user_1",
            "tenant_id": "org_1",
            "role": "member",
        }
        await store.upsert_user(user)
        user.update(role="admin", email="ada.updated@example.com")
        await store.save_login(user, "opaque-secret", "encrypted-workos-session")
        cursor = await conn.execute("SELECT * FROM users")
        rows = await cursor.fetchall()
        assert len(rows) == 1
        assert rows[0]["role"] == "admin"
        assert rows[0]["email"] == "ada.updated@example.com"
        await store.upsert_user({**user, "tenant_id": "org_2", "role": "viewer"})
        cursor = await conn.execute("SELECT count(*) AS n FROM users")
        assert (await cursor.fetchone())["n"] == 2
        cursor = await conn.execute("SELECT token_hash FROM auth_sessions")
        assert (await cursor.fetchone())["token_hash"] == token_hash("opaque-secret")
        async with store.locked_session("opaque-secret") as (_, row):
            assert row["role"] == "admin"
            assert row["tenant_id"] == "org_1"
        await store.delete_session("opaque-secret")
        async with store.locked_session("opaque-secret") as (_, row):
            assert row is None
        await store.save_login(user, "expired", "encrypted")
        await conn.execute("UPDATE auth_sessions SET expires_at = now() - interval '1 second'")
        async with store.locked_session("expired") as (_, row):
            assert row is None
        await store.setup()
        cursor = await conn.execute("SELECT count(*) AS n FROM auth_sessions")
        assert (await cursor.fetchone())["n"] == 0
