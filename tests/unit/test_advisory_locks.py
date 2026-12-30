"""Ensure all PostgreSQL advisory lock IDs remain globally unique."""

from __future__ import annotations

import pytest

from ai_engineer_lab.api import schema_warmup
from ai_engineer_lab.evaluation import feedback_store
from ai_engineer_lab.jobs import migrations
from ai_engineer_lab.persistence import (
    access_requests,
    chat_review,
    chat_store,
    ci_gate_store,
    eval_policy_store,
    hitl_ledger,
    invitation_ledger,
    limits_store,
    usage_ledger,
)
from ai_engineer_lab.persistence.locks import AdvisoryLock

pytestmark = pytest.mark.unit


def test_advisory_lock_values_are_globally_unique() -> None:
    values = [lock.value for lock in AdvisoryLock]
    assert len(values) == len(set(values))


def test_store_lock_constants_match_registry_and_do_not_collide() -> None:
    mapping = {
        "schema_warmup": schema_warmup.WARMUP_LOCK_ID,
        "feedback_store": feedback_store.MIGRATION_LOCK_ID,
        "jobs_migration": migrations.MIGRATION_LOCK_ID,
        "jobs_reconciler": migrations.RECONCILER_LOCK_ID,
        "invitation_ledger": invitation_ledger.SETUP_LOCK_ID,
        "access_requests": access_requests.SETUP_LOCK_ID,
        "chat_review": chat_review.SETUP_LOCK_ID,
        "chat_store": chat_store.SETUP_LOCK_ID,
        "hitl_ledger": hitl_ledger.SETUP_LOCK_ID,
        "usage_ledger": usage_ledger.SETUP_LOCK_ID,
        "limits_store": limits_store.SETUP_LOCK_ID,
        "eval_policy_store": eval_policy_store.SETUP_LOCK_ID,
        "ci_gate_store": ci_gate_store.SETUP_LOCK_ID,
    }
    assert len(mapping) == len(set(mapping.values())), f"duplicate advisory lock IDs: {mapping}"
    assert schema_warmup.WARMUP_LOCK_ID == AdvisoryLock.SCHEMA_WARMUP
    assert invitation_ledger.SETUP_LOCK_ID == AdvisoryLock.INVITATION_LEDGER_SETUP
    assert access_requests.SETUP_LOCK_ID == AdvisoryLock.ACCESS_REQUESTS_SETUP
    assert chat_review.SETUP_LOCK_ID == AdvisoryLock.CHAT_REVIEW_SETUP
    assert feedback_store.MIGRATION_LOCK_ID == AdvisoryLock.FEEDBACK_STORE_MIGRATION
    assert migrations.MIGRATION_LOCK_ID == AdvisoryLock.ASYNC_JOBS_MIGRATION
    assert migrations.RECONCILER_LOCK_ID == AdvisoryLock.ASYNC_JOBS_RECONCILER
