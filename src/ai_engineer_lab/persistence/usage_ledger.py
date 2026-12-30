"""What each organization, workspace and person spent, per model and per day: the platform's record of token use.

One row per ``(organization, day, workspace, user, model, source)``, added to as requests finish. This is the table
the platform supervisor's usage screens, the budgets and the month-end projection read (docs/usage_ledger.md). It holds
counts and prices, never a prompt or an answer, so a supervisor can read all of it without seeing anyone's content.

Why it is not MLflow and not ``chat_messages``:

* **MLflow traces are per organization workspace** and best effort; adding them up across organizations would be one
  query per organization, and a trace that failed to export would be spend nobody could see.
* **``chat_messages`` only has saved conversations.** A chat the user chose not to save, a document question and a
  prompt-lab run spend tokens too.

Rules:

* **Written after the answer exists, best effort.** A ledger that cannot be written is logged and never turns a
  finished answer into an error (``record_usage`` never raises). Redis (the daily quota) and this table are two
  records of the same spend; the quota is what limits, this is what reports.
* **Through a small pool of its own** (``POOL_MAX`` connections per API process), so the write costs no new connection
  per request and cannot take more than that share of the database's ``max_connections``. A request waits at most
  ``POOL_WAIT_SECONDS`` for a free one. When the database cannot be reached the ledger is skipped for
  ``COOL_OFF_SECONDS``, so an outage costs requests nothing instead of a timeout each; the skipped requests are logged
  with their ids.
* **Cost is fixed when it is incurred**, from the price configured then (``LLM_PRICING``), so a later price change does
  not rewrite last month. A call whose model has no price adds no cost and is counted in ``unpriced_calls``: unknown is
  not zero.
* **Workspace** is ``project_id`` as everywhere in the code (the UI says workspace). ``''`` means the spend was not made
  in a workspace: a personal chat, a question put to the whole organization's documents. That is a real bucket, not a
  gap to hide.
* **Days are UTC.** The month a supervisor reports is a UTC month.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from ai_engineer_lab.core.config import Settings, get_settings
from ai_engineer_lab.persistence._db import ensure_ready, open_store_connection
from ai_engineer_lab.persistence.locks import AdvisoryLock

logger = logging.getLogger(__name__)

SETUP_LOCK_ID = AdvisoryLock.USAGE_LEDGER_SETUP
SOURCES = ("chat", "agent", "rag", "prompt_lab")
NO_WORKSPACE = ""
UNKNOWN_MODEL = "unknown"
ANONYMOUS = "anonymous"
CONNECT_TIMEOUT_SECONDS = 3
POOL_MIN = 1
POOL_MAX = 4
POOL_FIRST_CONNECT_SECONDS = (
    3.0  # the first use of a pool waits this long for a connection and the table
)
POOL_WAIT_SECONDS = (
    1.0  # a request waits this long for a free connection, then goes without its row
)
COOL_OFF_SECONDS = 30.0
COUNT_MEASURES = (
    "sum(calls)::bigint AS calls, sum(input_tokens)::bigint AS input_tokens, "
    "sum(output_tokens)::bigint AS output_tokens, sum(total_tokens)::bigint AS total_tokens, "
    "sum(estimated_tokens)::bigint AS estimated_tokens"
)
COST_MEASURES = ", sum(cost_usd)::float8 AS cost_usd, sum(unpriced_calls)::bigint AS unpriced_calls"
_pools: dict[str, ConnectionPool] = {}
_pools_lock = threading.Lock()
_cool_off_until: dict[
    str, float
] = {}  # database -> time.monotonic() until which the ledger is skipped


def _in_cool_off(uri: str) -> bool:
    with _pools_lock:
        return _cool_off_until.get(uri, 0.0) > time.monotonic()


def _mark_cool_off(uri: str) -> None:
    with _pools_lock:
        _cool_off_until[uri] = time.monotonic() + COOL_OFF_SECONDS


@dataclass(frozen=True)
class UsageEvent:
    """The tokens one request spent on one model."""

    tenant_id: str
    user_id: str
    model: str
    source: str
    project_id: str | None = None
    calls: int = 1
    input_tokens: int = 0
    output_tokens: int = 0
    # What the provider (or an estimate, when it reported nothing) says the whole was. At least input + output.
    total_tokens: int = 0
    # The part of ``total_tokens`` the provider did not break down (a rough estimate, or a total with no input/output
    # split). Its cost is unknown, because a price needs the split.
    estimated_tokens: int = 0
    # None: the model has no price, so the cost is unknown.
    cost_usd: float | None = None

    def __post_init__(self) -> None:
        if self.source not in SOURCES:
            raise ValueError(f"unknown usage source {self.source!r}")
        if not self.tenant_id:
            raise ValueError("tenant_id is required")


def _numbers(row: dict[str, Any]) -> dict[str, int | float]:
    """A row of sums as numbers: money as a float, every count as an int, a missing sum as zero."""
    return {k: float(v or 0) if k == "cost_usd" else int(v or 0) for k, v in row.items()}


@dataclass(frozen=True)
class UsageRow:
    tenant_id: str
    day: date
    project_id: str
    user_id: str
    model: str
    source: str
    calls: int
    input_tokens: int
    output_tokens: int
    total_tokens: int
    estimated_tokens: int
    cost_usd: float
    unpriced_calls: int


def events_from_meter(
    meter: Any,
    *,
    tenant_id: str,
    user_id: str,
    source: str,
    project_id: str | None = None,
) -> list[UsageEvent]:
    """One event per model the run called, from a ``clients.usage.UsageMeter`` (routing and answer models separately)."""
    return [
        UsageEvent(
            tenant_id=tenant_id,
            user_id=user_id,
            model=model or UNKNOWN_MODEL,
            source=source,
            project_id=project_id,
            calls=used.calls,
            input_tokens=used.input_tokens,
            output_tokens=used.output_tokens,
            total_tokens=used.input_tokens + used.output_tokens,
            cost_usd=None if used.unpriced_calls else round(used.cost_usd, 8),
        )
        for model, used in meter.by_model.items()
    ]


def event_for_call(
    settings: Any,
    *,
    tenant_id: str | None,
    user_id: str | None,
    model: str | None,
    source: str,
    input_tokens: int | None,
    output_tokens: int | None,
    total_tokens: int,
    project_id: str | None = None,
) -> list[UsageEvent]:
    """The event for a request that made one model call, or none when there is no organization to put it under.

    ``input_tokens`` and ``output_tokens`` are None when the provider gave no split (or no usage at all):
    ``total_tokens`` is then counted as ``estimated_tokens`` and the cost is unknown, because it cannot be priced without
    the split.
    """
    if not tenant_id or total_tokens <= 0:
        return []
    from ai_engineer_lab.core.pricing import cost_usd

    estimated = input_tokens is None and output_tokens is None
    return [
        UsageEvent(
            tenant_id=tenant_id,
            user_id=user_id or ANONYMOUS,
            model=model or UNKNOWN_MODEL,
            source=source,
            project_id=project_id,
            input_tokens=input_tokens or 0,
            output_tokens=output_tokens or 0,
            total_tokens=total_tokens,
            estimated_tokens=total_tokens if estimated else 0,
            cost_usd=None
            if estimated
            else cost_usd(settings, model, input_tokens or 0, output_tokens or 0),
        )
    ]


class UsageLedger:
    def __init__(self, connection: psycopg.Connection[Any]) -> None:
        self.connection = connection

    def setup(self) -> None:
        with self.connection.transaction():
            self.connection.execute("SELECT pg_advisory_xact_lock(%s)", (SETUP_LOCK_ID,))
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS usage_daily (
                    tenant_id TEXT NOT NULL,
                    day DATE NOT NULL,
                    project_id TEXT NOT NULL DEFAULT '',
                    user_id TEXT NOT NULL,
                    model TEXT NOT NULL,
                    source TEXT NOT NULL CHECK (source IN ('chat', 'agent', 'rag', 'prompt_lab')),
                    calls INTEGER NOT NULL DEFAULT 0,
                    input_tokens BIGINT NOT NULL DEFAULT 0,
                    output_tokens BIGINT NOT NULL DEFAULT 0,
                    total_tokens BIGINT NOT NULL DEFAULT 0,
                    estimated_tokens BIGINT NOT NULL DEFAULT 0,
                    cost_usd NUMERIC(16, 8) NOT NULL DEFAULT 0,
                    unpriced_calls INTEGER NOT NULL DEFAULT 0,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (tenant_id, day, project_id, user_id, model, source)
                )
                """
            )
            # The platform reads across organizations by day.
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS usage_daily_day_idx ON usage_daily (day, tenant_id)"
            )

    def add(self, events: Iterable[UsageEvent], day: date | None = None) -> None:
        """Add events to the day's rows, all or none. Adding is a sum, so replicas never overwrite each other."""
        today = day or datetime.now(UTC).date()
        rows = [
            (
                e.tenant_id,
                today,
                e.project_id or NO_WORKSPACE,
                e.user_id or ANONYMOUS,
                e.model or UNKNOWN_MODEL,
                e.source,
                e.calls,
                e.input_tokens,
                e.output_tokens,
                e.total_tokens,
                e.estimated_tokens,
                e.cost_usd or 0,
                e.calls if e.cost_usd is None else 0,
            )
            for e in events
        ]
        if not rows:
            return
        with self.connection.transaction(), self.connection.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO usage_daily (tenant_id, day, project_id, user_id, model, source, calls, input_tokens,
                                         output_tokens, total_tokens, estimated_tokens, cost_usd, unpriced_calls)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, day, project_id, user_id, model, source) DO UPDATE SET
                    calls = usage_daily.calls + EXCLUDED.calls,
                    input_tokens = usage_daily.input_tokens + EXCLUDED.input_tokens,
                    output_tokens = usage_daily.output_tokens + EXCLUDED.output_tokens,
                    total_tokens = usage_daily.total_tokens + EXCLUDED.total_tokens,
                    estimated_tokens = usage_daily.estimated_tokens + EXCLUDED.estimated_tokens,
                    cost_usd = usage_daily.cost_usd + EXCLUDED.cost_usd,
                    unpriced_calls = usage_daily.unpriced_calls + EXCLUDED.unpriced_calls,
                    updated_at = now()
                """,
                rows,
            )

    def summary(
        self, tenant_id: str, first: date, last: date, *, with_cost: bool = False
    ) -> dict[str, Any]:
        """One organization's use for the days ``first`` to ``last`` (inclusive), grouped five ways, in one snapshot.

        Every list adds up to ``totals``: they are read in one transaction, so a request that finishes meanwhile is in
        all of them or none. ``project_id`` is ``''`` for spend made in no workspace. Largest first. Money (``cost_usd``
        and ``unpriced_calls``) is only selected for the platform supervisor (``with_cost``): an organization's own
        screen is built from a query that never reads it.
        """
        measures = COUNT_MEASURES + (COST_MEASURES if with_cost else "")
        where = "FROM usage_daily WHERE tenant_id = %s AND day BETWEEN %s AND %s"
        arguments = (tenant_id, first, last)

        def grouped(columns: str, order: str = "total_tokens DESC") -> list[dict[str, Any]]:
            return self.connection.execute(
                f"SELECT {columns}, {measures} {where} GROUP BY {columns} ORDER BY {order}, {columns}",
                arguments,
            ).fetchall()

        with self.connection.transaction():
            self.connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            totals = (
                self.connection.execute(f"SELECT {measures} {where}", arguments).fetchone() or {}
            )
            return {
                "totals": _numbers(totals),
                "by_day": grouped("day", "day"),
                "by_model": grouped("model"),
                "by_workspace": grouped("project_id"),
                "by_user": grouped("user_id"),
                "by_workspace_user": grouped("project_id, user_id"),
            }

    def organizations(self, first: date, last: date) -> list[dict[str, Any]]:
        """Every organization's use and cost for the days ``first`` to ``last``, largest first: the platform
        supervisor's view across organizations. Counts and money only."""
        return self.connection.execute(
            f"SELECT tenant_id, {COUNT_MEASURES}{COST_MEASURES} FROM usage_daily WHERE day BETWEEN %s AND %s "
            "GROUP BY tenant_id ORDER BY total_tokens DESC, tenant_id",
            (first, last),
        ).fetchall()

    def models(
        self, first: date, last: date, *, exclude_tenant: str | None = None
    ) -> list[dict[str, Any]]:
        """Every model's use and cost across all organizations for the days ``first`` to ``last``, largest first: the
        platform supervisor's share-by-model view. ``exclude_tenant`` leaves one organization out (the platform's own)."""
        return self.connection.execute(
            f"SELECT model, {COUNT_MEASURES}{COST_MEASURES} FROM usage_daily "
            "WHERE day BETWEEN %s AND %s AND tenant_id <> %s GROUP BY model ORDER BY total_tokens DESC, model",
            (first, last, exclude_tenant or ""),
        ).fetchall()

    def daily_by_tenant(self, first: date, last: date) -> list[dict[str, Any]]:
        """One row per organization and day for the days ``first`` to ``last``: what a month projection is built from."""
        return self.connection.execute(
            "SELECT tenant_id, day, sum(total_tokens)::bigint AS total_tokens, sum(cost_usd)::float8 AS cost_usd, "
            "sum(unpriced_calls)::bigint AS unpriced_calls FROM usage_daily WHERE day BETWEEN %s AND %s "
            "GROUP BY tenant_id, day ORDER BY tenant_id, day",
            (first, last),
        ).fetchall()

    def month_spend(self, tenant_id: str, first: date, last: date) -> dict[str, float]:
        """What the organization has spent in dollars between ``first`` and ``last``, per workspace (``''`` is spend in
        no workspace). Only calls with a price count: a budget cannot limit what was never priced."""
        found = self.connection.execute(
            "SELECT project_id, sum(cost_usd)::float8 AS cost FROM usage_daily "
            "WHERE tenant_id = %s AND day BETWEEN %s AND %s GROUP BY project_id",
            (tenant_id, first, last),
        ).fetchall()
        return {row["project_id"]: float(row["cost"] or 0.0) for row in found}

    def has_usage(self, tenant_id: str) -> bool:
        """Whether the organization has ever been recorded: the supervisor can only open an organization the ledger knows."""
        return (
            self.connection.execute(
                "SELECT 1 FROM usage_daily WHERE tenant_id = %s LIMIT 1", (tenant_id,)
            ).fetchone()
            is not None
        )

    def workspace_names(self, tenant_id: str) -> dict[str, str]:
        """The names of an organization's workspaces, for the supervisor's screen: names only, nothing they hold. Empty
        when the organization has no workspace table yet."""
        try:
            found = self.connection.execute(
                "SELECT id, name FROM tenant_projects WHERE tenant_id = %s", (tenant_id,)
            ).fetchall()
        except psycopg.errors.UndefinedTable:
            return {}
        return {row["id"]: row["name"] for row in found}

    def rows(self, tenant_id: str, first: date, last: date) -> list[UsageRow]:
        """One organization's rows for the days ``first`` to ``last`` (inclusive), oldest first."""
        found = self.connection.execute(
            """
            SELECT tenant_id, day, project_id, user_id, model, source, calls, input_tokens, output_tokens,
                   total_tokens, estimated_tokens, cost_usd, unpriced_calls
            FROM usage_daily
            WHERE tenant_id = %s AND day BETWEEN %s AND %s
            ORDER BY day, project_id, user_id, model, source
            """,
            (tenant_id, first, last),
        ).fetchall()
        return [UsageRow(**{**row, "cost_usd": float(row["cost_usd"])}) for row in found]


@contextmanager
def postgres_usage_ledger(
    settings: Settings | None = None, conn_string: str | None = None
) -> Iterator[UsageLedger]:
    """A ledger on a connection of its own, closed when the block ends: for reports, scripts and tests. A request uses
    ``pooled_usage_ledger`` (through ``record_usage``)."""
    with open_store_connection(
        settings, conn_string, connect_timeout=CONNECT_TIMEOUT_SECONDS
    ) as connection:
        ledger = UsageLedger(connection)
        ensure_ready("usage_ledger", connection, ledger.setup)
        yield ledger


def pool_for(uri: str) -> ConnectionPool:
    """The pool for this database, made on first use (so after the web server forks, never before) with the table."""
    with _pools_lock:
        pool = _pools.get(uri)
        if pool is not None:
            return pool
        if _cool_off_until.get(uri, 0.0) > time.monotonic():
            # Another request found the database down while this one waited for the lock: do not try again at once.
            raise psycopg.OperationalError("the usage ledger's database is in cool-off")
        pool = ConnectionPool(
            uri,
            min_size=POOL_MIN,
            max_size=POOL_MAX,
            kwargs={
                "row_factory": dict_row,
                "autocommit": True,
                "connect_timeout": CONNECT_TIMEOUT_SECONDS,
            },
            check=ConnectionPool.check_connection,  # a connection the server dropped is replaced, not handed out
            timeout=POOL_WAIT_SECONDS,
            open=False,
            name="usage-ledger",
        )
        try:
            pool.open(wait=True, timeout=POOL_FIRST_CONNECT_SECONDS)
            with pool.connection(timeout=POOL_FIRST_CONNECT_SECONDS) as connection:
                UsageLedger(connection).setup()
        except BaseException:
            pool.close()
            raise
        _pools[uri] = pool
        return pool


@contextmanager
def pooled_usage_ledger(
    settings: Settings | None = None, conn_string: str | None = None
) -> Iterator[UsageLedger]:
    """A ledger on a pooled connection, handed back to the pool when the block ends."""
    uri = conn_string or (settings or get_settings()).postgres_tracking_uri
    with pool_for(uri).connection() as connection:
        yield UsageLedger(connection)


def close_usage_pools() -> None:
    """Close every pool: at shutdown, and between tests."""
    with _pools_lock:
        pools = list(_pools.values())
        _pools.clear()
        _cool_off_until.clear()
    for pool in pools:
        pool.close()


def record_usage(
    events: Sequence[UsageEvent],
    *,
    settings: Settings | None = None,
    request_id: str = "unknown",
    conn_string: str | None = None,
) -> None:
    """Add a finished request's usage to today's rows. Never raises: the answer already exists.

    A database that cannot be reached starts a cool-off (``COOL_OFF_SECONDS``) during which requests skip the ledger
    without waiting. Any other failure (a row the table refuses) is logged for that request alone.
    """
    if not events:
        return
    uri = ""
    try:
        uri = conn_string or (settings or get_settings()).postgres_tracking_uri
        if _in_cool_off(uri):
            logger.warning("usage ledger unavailable: request %s was not recorded", request_id)
            return
        with pooled_usage_ledger(settings, uri) as ledger:
            ledger.add(events)
    except psycopg.OperationalError as exc:  # no connection (this includes the pool's timeouts)
        if uri:
            _mark_cool_off(uri)
        logger.warning(
            "could not record usage for request %s: %s (skipping the ledger for %.0f s)",
            request_id,
            type(exc).__name__,
            COOL_OFF_SECONDS,
        )
    except Exception as exc:
        logger.warning("could not record usage for request %s: %s", request_id, type(exc).__name__)
