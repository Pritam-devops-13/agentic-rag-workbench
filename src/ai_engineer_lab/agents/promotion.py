"""Pure promotion-gate records and rollback rules for agent versions (no MLflow, no HTTP)."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from ai_engineer_lab.agents.evaluation import (
    EvaluationView,
    GatePolicy,
    GateResult,
    check_gate,
)

logger = logging.getLogger(__name__)

# The version tag that says how a version went live (see ``PromotionRecord``).
GATE_TAG = "promotion.gate"
GATE_RECORD_VERSION = 1
MIN_OVERRIDE_CHARS = 10
MAX_OVERRIDE_CHARS = 300
_MAX_RECORDED_REASONS = 5
_MAX_REASON_CHARS = 200
NOT_A_ROLLBACK = "It has never been live, so promoting it is not a rollback."

PromotionOutcome = Literal["created", "passed", "overridden", "ungated"]
PromotionMode = Literal["warn", "require_eval"]


class PromotionRecord(BaseModel):
    """How a version went live, kept on the version (tag ``promotion.gate``). The latest promotion of the version is what is kept.

    ``outcome``: ``created`` (the first version of an agent, live from the start), ``passed`` (the gate was on and the evaluation
    was good enough), ``overridden`` (the gate was on, the evaluation was not good enough, and ``override_reason`` says why it was
    promoted anyway) or ``ungated`` (the gate was off; ``reasons`` is what it would have said, so the records show what turning it
    on would change). Any record means the version has been live, which is what makes a return to it a rollback."""

    outcome: PromotionOutcome
    mode: PromotionMode
    at: str
    by: str | None = None
    reasons: list[str] = Field(default_factory=list)
    override_reason: str | None = None

    def to_tag(self) -> str:
        data = self.model_dump(exclude_none=True)
        data["reasons"] = [r[:_MAX_REASON_CHARS] for r in self.reasons[:_MAX_RECORDED_REASONS]]
        return json.dumps({"v": GATE_RECORD_VERSION, **data}, separators=(",", ":"), sort_keys=True)


def promotion_from_tag(raw: str | None) -> PromotionRecord | None:
    """The record on a version, or None when there is none, it has another schema version, or it cannot be read."""
    if not raw:
        return None
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("v") != GATE_RECORD_VERSION:
            return None
        return PromotionRecord.model_validate(data)
    except (ValueError, TypeError, ValidationError) as exc:
        logger.warning("a promotion record could not be read: %s", exc)
        return None


def validate_override_reason(override_reason: str | None) -> str | None:
    """Return the trimmed override reason, or None when blank; raise ``ValueError`` if non-blank and out of bounds."""
    reason = (override_reason or "").strip() or None
    if reason is None:
        return None
    if len(reason) < MIN_OVERRIDE_CHARS or len(reason) > MAX_OVERRIDE_CHARS:
        raise ValueError(
            f"Override reason must be between {MIN_OVERRIDE_CHARS} and {MAX_OVERRIDE_CHARS} characters."
        )
    return reason


def is_rollback(version: int, production: int | None, tags: Mapping[str, str]) -> bool:
    """Whether making ``version`` live needs no gate: it already is, or it is a return to a version that was live before.

    "Was live before" is its promotion record, written whenever a version goes live through this API. A lower number is not
    enough. A version older than the live one that has no record (staged and never promoted, or live before records existed) is
    gated like any other; for the latter an override reason is a one-time cost."""
    if production is None:
        return False
    if version == production:
        return True
    return version < production and promotion_from_tag(tags.get(GATE_TAG)) is not None


def gate_result(
    view: EvaluationView | None, policy: GatePolicy, version: int, production: int | None
) -> GateResult:
    """``check_gate``, with a note saying why an older version is being gated at all when it fails."""
    result = check_gate(view, policy)
    if not result.passed and production is not None and version < production:
        return GateResult(False, (NOT_A_ROLLBACK, *result.reasons))
    return result


def build_promotion_record(
    *,
    outcome: PromotionOutcome,
    mode: PromotionMode,
    actor: str | None = None,
    reasons: list[str] | tuple[str, ...] = (),
    override_reason: str | None = None,
    now: datetime | None = None,
) -> PromotionRecord:
    return PromotionRecord(
        outcome=outcome,
        mode=mode,
        at=(now or datetime.now(UTC)).isoformat(timespec="seconds"),
        by=actor,
        reasons=list(reasons),
        override_reason=override_reason,
    )
