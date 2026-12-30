"""The message that travels through RabbitMQ.

It is deliberately thin: just enough to find the job. The payload, the tenant and the identity are read
from the job row, never from the message, so a forged or stale message cannot change what runs or for
whom. Readers ignore fields they do not know (forward compatible) and refuse a newer major version.
"""

from __future__ import annotations

import json
import math
import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ai_engineer_lab.core._types import is_real_int

SCHEMA_VERSION = 1
SUPPORTED_MAJOR = 1


class MalformedMessage(ValueError):
    """The body is not a valid dispatch message at all (bad JSON, missing fields)."""


class UnsupportedSchema(ValueError):
    """A well-formed message of a newer major version than this code understands."""

    def __init__(self, version: int) -> None:
        super().__init__(f"unsupported schema version {version}")
        self.version = version


class JobDispatchV1(BaseModel):
    model_config = ConfigDict(extra="ignore")

    schema_version: int = Field(default=SCHEMA_VERSION, ge=1)
    message_id: str
    job_id: str
    job_type: str
    attempt: int = Field(ge=1)
    correlation_id: str | None = None
    enqueued_at: str | None = None


def dispatch_body(
    *,
    job_id: str,
    job_type: str,
    attempt: int,
    correlation_id: str | None,
    message_id: str | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "message_id": message_id or str(uuid.uuid4()),
        "job_id": job_id,
        "job_type": job_type,
        "attempt": attempt,
        "correlation_id": correlation_id,
        "enqueued_at": datetime.now(UTC).isoformat(),
    }


def parse_dispatch(body: bytes | str) -> JobDispatchV1:
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise MalformedMessage("body is not JSON") from exc
    if not isinstance(data, dict):
        raise MalformedMessage("body is not a JSON object")
    version = data.get("schema_version", 1)
    if (
        isinstance(version, bool)
        or not isinstance(version, (int, float))
        or not math.isfinite(version)
        or (isinstance(version, float) and not version.is_integer())
    ):
        raise MalformedMessage("invalid dispatch message: schema_version must be an integer")
    if version > SUPPORTED_MAJOR:
        raise UnsupportedSchema(int(version))
    if not is_real_int(version):
        raise MalformedMessage("invalid dispatch message: schema_version must be an integer")
    try:
        return JobDispatchV1.model_validate(data)
    except ValidationError as exc:
        raise MalformedMessage(f"invalid dispatch message: {exc.error_count()} error(s)") from exc
