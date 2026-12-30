"""Which agent runs are going and which of them their person has told to stop (core/cancellation.py), shared between replicas.

Two small keys in the state Redis, both with a lifetime so that nothing outlives a crashed process:

* ``agent:run:<run id>``: written when a streamed run starts, holds who started it. The run id is made by the server for each run
  (never taken from the client: a header the caller chooses could name another person's run). It is what the screen is given and
  what a stop names. A run with no record cannot be stopped.
* ``agent:cancel:<run id>``: written by a stop, looked at by the run at each of its boundaries.

A stop is accepted only from the person who started the run, in the same organization; for anyone else, and for a run that is
unknown or already over, the answer is the same ("not found"), so a stop cannot be used to find out which runs exist.

Reading the flag **fails open** (an unreachable Redis is "not stopped": a courtesy must not be what ends runs); a run whose record
could not be written says so (``cancellable: false``) and the screen then only closes the stream, as it always did. Writing a stop
does not fail open: the person pressed the button and must be told whether it took.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from ai_engineer_lab.api.guardrail_metrics import LIMITER_FAIL_OPEN
from ai_engineer_lab.core.cancellation import cancellable

logger = logging.getLogger(__name__)

# Longest a record is kept if nothing ends it: a run that crashed with its process. A run that finishes removes both keys itself.
RECORD_TTL_SECONDS = 3600


def new_run_id() -> str:
    return uuid.uuid4().hex


def _run_key(run_id: str) -> str:
    return f"agent:run:{run_id}"


def _cancel_key(run_id: str) -> str:
    return f"agent:cancel:{run_id}"


class RunControl:
    """The run records and stop flags, over a Redis-like ``backend`` (``set``/``get``/``exists``/``delete``)."""

    def __init__(self, backend: Any, *, ttl_seconds: int = RECORD_TTL_SECONDS) -> None:
        self._backend = backend
        self._ttl = ttl_seconds

    def start(self, run_id: str, user_id: str, tenant_id: str | None) -> bool:
        """Record that ``user_id`` is running ``run_id``. False (and counted) when it could not be written: not stoppable."""
        try:
            self._backend.set(_run_key(run_id), json.dumps({"user": user_id, "tenant": tenant_id}), ex=self._ttl)
            return True
        except Exception as exc:
            LIMITER_FAIL_OPEN.labels("cancel_register").inc()
            logger.warning("run %s cannot be stopped: its record was not written (%s)", run_id, type(exc).__name__)
            return False

    def request_stop(self, run_id: str, user_id: str, tenant_id: str | None) -> bool:
        """Tell ``run_id`` to stop. False when there is no such run for this person (unknown, over, or someone else's).

        Raises when Redis cannot be used: the person is told it did not take."""
        raw = self._backend.get(_run_key(run_id))
        if not raw:
            return False
        try:
            owner = json.loads(raw)
        except ValueError:
            return False
        if owner.get("user") != user_id or owner.get("tenant") != tenant_id:
            return False
        self._backend.set(_cancel_key(run_id), "1", ex=self._ttl)
        return True

    def is_stopped(self, run_id: str) -> bool:
        """Has ``run_id`` been told to stop? Never raises; an answer that cannot be had is "no"."""
        try:
            return bool(self._backend.exists(_cancel_key(run_id)))
        except Exception as exc:
            LIMITER_FAIL_OPEN.labels("cancel_read").inc()
            logger.warning("the stop flag of run %s was not read (%s): taken as not stopped", run_id, type(exc).__name__)
            return False

    def finish(self, run_id: str) -> None:
        """The run is over: forget it. Never raises (both keys expire by themselves)."""
        for key in (_run_key(run_id), _cancel_key(run_id)):
            try:
                self._backend.delete(key)
            except Exception as exc:
                logger.debug("run record %s not removed (%s)", key, type(exc).__name__)


@contextmanager
def stoppable_run(control: RunControl | None, run_id: str, user_id: str, tenant_id: str | None) -> Iterator[bool]:
    """Make the run inside this block stoppable. Yields whether it is (False without a ``control``, or when the record could not
    be written); the run's record and flag are removed when the block ends, however it ends."""
    if control is None or not control.start(run_id, user_id, tenant_id):
        yield False
        return
    try:
        with cancellable(lambda: control.is_stopped(run_id)):
            yield True
    finally:
        control.finish(run_id)


def run_control_or_none(get_backend: Callable[[], Any]) -> RunControl | None:
    """A ``RunControl`` on the state Redis, or None while it cannot be used (counted): the run then goes on, not stoppable."""
    try:
        return RunControl(get_backend())
    except Exception as exc:
        LIMITER_FAIL_OPEN.labels("cancel_register").inc()
        logger.warning("runs cannot be stopped right now: the state Redis is not usable (%s)", type(exc).__name__)
        return None
