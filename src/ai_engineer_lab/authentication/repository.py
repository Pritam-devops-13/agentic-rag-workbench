"""PostgreSQL user metadata and opaque, revocable application sessions."""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import psycopg
from psycopg.rows import dict_row

from ai_engineer_lab.authentication.types import AuthUserRecord
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.persistence.locks import AdvisoryLock


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class UserStore:
    def __init__(self, settings: Settings, *, pool: Any | None = None):
        self.settings = settings
        self._pool = pool
        self._owns_pool = False

    def _conninfo_kwargs(self) -> dict[str, Any]:
        s = self.settings
        return {
            "host": s.postgres_host,
            "port": s.postgres_port,
            "dbname": s.postgres_db,
            "user": s.postgres_user,
            "password": s.postgres_password.get_secret_value() if s.postgres_password else "",
            "connect_timeout": 5,
            "row_factory": dict_row,
        }

    async def open(self, *, min_size: int = 1, max_size: int = 10) -> None:
        """Open an async connection pool so authenticated requests reuse TCP connections."""
        if self._pool is not None:
            return
        from psycopg_pool import AsyncConnectionPool

        pool: AsyncConnectionPool[psycopg.AsyncConnection[dict[str, Any]]] = AsyncConnectionPool(
            kwargs=self._conninfo_kwargs(),
            min_size=min_size,
            max_size=max_size,
            open=False,
            check=AsyncConnectionPool.check_connection,
        )
        await pool.open(wait=False)
        self._pool = pool
        self._owns_pool = True

    async def close(self) -> None:
        """Close the pool if this store opened it (no-op for unpooled or externally owned pools)."""
        if self._pool is not None and self._owns_pool:
            await self._pool.close()
        if self._owns_pool:
            self._pool = None
            self._owns_pool = False

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[psycopg.AsyncConnection[dict[str, Any]]]:
        if self._pool is not None:
            async with self._pool.connection() as conn:
                yield conn
            return
        async with await psycopg.AsyncConnection.connect(**self._conninfo_kwargs()) as conn:
            yield conn

    async def setup(self) -> None:
        async with self.connection() as conn, conn.transaction():
            # Serialize first-time DDL across workers; IF NOT EXISTS alone can
            # still race on PostgreSQL's system catalogs during table creation.
            await conn.execute(
                "SELECT pg_advisory_xact_lock(%s)", (int(AdvisoryLock.AUTH_STORE_SETUP),)
            )
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    workos_id TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    first_name TEXT,
                    last_name TEXT,
                    email TEXT NOT NULL,
                    role TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (workos_id, tenant_id)
                )
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS auth_sessions (
                    token_hash TEXT PRIMARY KEY,
                    workos_id TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    sealed_session TEXT NOT NULL,
                    expires_at TIMESTAMPTZ NOT NULL,
                    FOREIGN KEY (workos_id, tenant_id)
                        REFERENCES users(workos_id, tenant_id) ON DELETE CASCADE
                )
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS auth_sessions_expires_idx
                ON auth_sessions (expires_at)
            """)
            await conn.execute("DELETE FROM auth_sessions WHERE expires_at <= now()")

    async def upsert_user(
        self,
        user: AuthUserRecord,
        conn: psycopg.AsyncConnection[dict[str, Any]] | None = None,
    ) -> None:
        if conn is None:
            async with self.connection() as conn:
                await self.upsert_user(user, conn)
            return
        await conn.execute(
            """
            INSERT INTO users (first_name, last_name, email, workos_id, tenant_id, role)
            VALUES (%(first_name)s, %(last_name)s, %(email)s, %(workos_id)s, %(tenant_id)s, %(role)s)
            ON CONFLICT (workos_id, tenant_id) DO UPDATE SET
                first_name = EXCLUDED.first_name, last_name = EXCLUDED.last_name,
                email = EXCLUDED.email, role = EXCLUDED.role, updated_at = now()
            WHERE (users.first_name, users.last_name, users.email, users.role)
                  IS DISTINCT FROM (EXCLUDED.first_name, EXCLUDED.last_name, EXCLUDED.email, EXCLUDED.role)
        """,
            user,
        )

    async def save_login(self, user: AuthUserRecord, token: str, sealed_session: str) -> None:
        # User upsert and session creation commit together; DB errors cannot
        # produce a successful login without its corresponding user record.
        async with self.connection() as conn, conn.transaction():
            await self.upsert_user(user, conn)
            await conn.execute("DELETE FROM auth_sessions WHERE expires_at <= now()")
            await conn.execute(
                """
                INSERT INTO auth_sessions (token_hash, workos_id, tenant_id, sealed_session, expires_at)
                VALUES (%s, %s, %s, %s, now() + %s * interval '1 second')
            """,
                (
                    token_hash(token),
                    user["workos_id"],
                    user["tenant_id"],
                    sealed_session,
                    self.settings.auth_session_seconds,
                ),
            )

    async def get_session(self, token: str) -> dict[str, Any] | None:
        """Read an unexpired session without locking, for the non-expired fast path."""
        async with self.connection() as conn:
            cursor = await conn.execute(
                """
                SELECT s.sealed_session, u.first_name, u.last_name, u.email,
                       u.workos_id, u.tenant_id, u.role
                FROM auth_sessions s JOIN users u USING (workos_id, tenant_id)
                WHERE s.token_hash = %s AND s.expires_at > now()
            """,
                (token_hash(token),),
            )
            return await cursor.fetchone()

    @asynccontextmanager
    async def locked_session(
        self, token: str
    ) -> AsyncIterator[tuple[psycopg.AsyncConnection[dict[str, Any]], dict[str, Any] | None]]:
        async with self.connection() as conn, conn.transaction():
            # Only one request may rotate a session's refresh token at a time.
            cursor = await conn.execute(
                """
                SELECT s.sealed_session, u.first_name, u.last_name, u.email,
                       u.workos_id, u.tenant_id, u.role
                FROM auth_sessions s JOIN users u USING (workos_id, tenant_id)
                WHERE s.token_hash = %s AND s.expires_at > now()
                FOR UPDATE OF s
            """,
                (token_hash(token),),
            )
            row = await cursor.fetchone()
            yield conn, row

    async def delete_session(self, token: str) -> None:
        async with self.connection() as conn:
            await conn.execute(
                "DELETE FROM auth_sessions WHERE token_hash = %s", (token_hash(token),)
            )
