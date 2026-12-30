"""Central registry of PostgreSQL advisory lock IDs.

Every table-setup or background-reconciler advisory lock in this database must be assigned a
distinct integer here so two setups can never deadlock when run concurrently or nested inside
schema warm-up.
"""

from __future__ import annotations

from enum import IntEnum


class AdvisoryLock(IntEnum):
    AUTH_STORE_SETUP = 714028691
    TENANT_STORE_SETUP = 714028692
    SCHEMA_WARMUP = 714028693
    FEEDBACK_STORE_MIGRATION = 714028694
    ASYNC_JOBS_MIGRATION = 714028695
    ASYNC_JOBS_RECONCILER = 714028696
    CHAT_STORE_SETUP = 714028697
    HITL_LEDGER_SETUP = 714028698
    USAGE_LEDGER_SETUP = 714028699
    LIMITS_STORE_SETUP = 714028700
    EVAL_POLICY_STORE_SETUP = 714028701
    CI_GATE_STORE_SETUP = 714028702
    INVITATION_LEDGER_SETUP = 714028703
    ACCESS_REQUESTS_SETUP = 714028704
    CHAT_REVIEW_SETUP = 714028705
