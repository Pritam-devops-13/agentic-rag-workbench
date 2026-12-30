"""What a user interface needs to show background jobs: a cheap poll, and plain-language status text.

UI clients stay thin and call this module, which is independent of a specific UI framework.

Polling is built for many people sharing one address behind the gateway: one request lists every unfinished job
of the caller, sends the ``ETag`` it last saw, and gets a bodiless 304 while nothing changed.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx

from ai_engineer_lab.clients._common import is_real_number, parse_iso_datetime
from ai_engineer_lab.clients.http_errors import BaseApiClient, error_detail

ACTIVE_STATES = frozenset({"PENDING", "QUEUED", "RUNNING", "RETRY_WAIT"})
FINISHED_STATES = frozenset({"COMPLETED", "FAILED", "CANCELLED"})

_STAGES = {
    "reading": "Reading the recorded chats",
    "extracting": "Reading the file",
    "chunking": "Splitting it into passages",
    "indexing": "Indexing",
    "judging": "Judging",
    "scoring": "Scoring",
    "summarizing": "Summarizing",
}


async def upload_document(
    client: httpx.AsyncClient,
    base_url: str,
    name: str,
    content: bytes,
    content_type: str | None,
    *,
    idempotency_key: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Upload a document asking for ``Prefer: respond-async`` (RFC 7240).

    Returns ``(status, body)``: 201 and the document when it was indexed during the request (jobs are off, or
    the deployment ignores the preference), or 202 and the job when indexing continues in the background.
    Raises ``httpx.HTTPStatusError`` for a refusal (unreadable file, too large, too many unfinished jobs).
    """
    headers = {"Prefer": "respond-async"}
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    response = await client.post(
        f"{base_url.rstrip('/')}/rag/documents",
        headers=headers,
        files={"file": (name, content, content_type or "application/octet-stream")},
    )
    response.raise_for_status()
    return response.status_code, dict(response.json())


class JobsUnavailable(Exception):
    """The deployment has background jobs switched off (or the job service is down)."""


def is_active(job: dict[str, Any]) -> bool:
    return job["state"] in ACTIVE_STATES


def label(job: dict[str, Any]) -> str:
    """A short name for the job: what the server says it is about (the file, for an ingestion), else its type."""
    return str(
        job.get("title") or (job.get("result") or {}).get("filename") or job.get("type") or "job"
    )


def progress_fraction(job: dict[str, Any]) -> float | None:
    """0..1 when the job reports how far it is, else None (show an indeterminate bar)."""
    progress = job.get("progress") or {}
    percent = progress.get("percent")
    if is_real_number(percent):
        return max(0.0, min(1.0, percent / 100))
    done, total = progress.get("done"), progress.get("total")
    if is_real_number(done) and is_real_number(total) and total:
        return max(0.0, min(1.0, done / total))
    return None


def _seconds_until(timestamp: str | None, now: datetime) -> int | None:
    when = parse_iso_datetime(timestamp)
    if when is None:
        return None
    return max(0, round((when - now).total_seconds()))


def _indexed_summary(result: dict[str, Any]) -> str:
    """What an upload job did: a new document, a new version (and how much of it was reused), or nothing."""
    version = result.get("version")
    if result.get("change") == "unchanged":
        return f"Unchanged: identical to version {version}, nothing was re-indexed"
    text = f"Indexed {result['chunk_count']} passages"
    if version is not None:
        text += f" as version {version}"
    reused = int(result.get("chunks_reused") or 0)
    if reused:
        text += f" ({reused} unchanged passages reused)"
    if result.get("published") is False:
        text += "; a draft: an administrator must publish it"
    return text


def _judge_summary(result: dict[str, Any]) -> str:
    count = int(result["sample_count"])
    if not count:
        return "Nothing to judge: no chats were recorded yet"
    text = (
        f"Judged {count} chats: average score {result.get('mean_score', 0):.2f}, "
        f"{round(100 * result.get('pass_rate', 0))}% passed"
    )
    resumed = int(result.get("resumed_from") or 0)
    if resumed:
        text += f" ({resumed} had already been judged before an interruption)"
    drift = result.get("drift")
    if isinstance(drift, dict) and drift.get("drifted"):
        text += f". Drift: {drift.get('explanation', 'the score moved')}"
    return text


def describe(job: dict[str, Any], *, now: datetime | None = None) -> str:
    """What is happening to this job, for a person."""
    now = now or datetime.now(UTC)
    state = job["state"]
    progress = job.get("progress") or {}
    if state in {"PENDING", "QUEUED"}:
        return "Waiting for a worker"
    if state == "RETRY_WAIT":
        seconds = _seconds_until(job.get("next_run_at"), now)
        when = "shortly" if seconds is None else f"in {seconds} s"
        return f"Hit a temporary problem; trying again {when} (attempt {job['attempt']} of {job['max_attempts']})"
    if state == "RUNNING":
        if job.get("cancel_requested"):
            return "Stopping…"
        text = _STAGES.get(str(progress.get("stage")), "Working")
        done, total = progress.get("done"), progress.get("total")
        if is_real_number(done) and is_real_number(total) and total:
            return f"{text}: {int(done)} of {int(total)}"
        return text
    if state == "COMPLETED":
        result = job.get("result") or {}
        if "chunk_count" in result:
            return _indexed_summary(result)
        if "sample_count" in result:
            return _judge_summary(result)
        return "Done"
    if state == "CANCELLED":
        return "Cancelled"
    error = job.get("error") or {}
    return f"Failed: {error.get('message') or 'the job did not finish'}"


class JobsApi(BaseApiClient):
    """The job endpoints, over an ``httpx.AsyncClient`` the caller owns (it carries the session)."""

    async def _request(self, method: str, *segments: str, **kwargs: Any) -> httpx.Response:
        try:
            response = await self._client.request(method, self._url(*segments), **kwargs)
        except httpx.TransportError as exc:
            raise JobsUnavailable(str(exc)) from exc
        if response.status_code == 503:
            raise JobsUnavailable(error_detail(response) or "Background jobs are unavailable.")
        return response

    async def poll_active(self, etag: str | None) -> tuple[list[dict[str, Any]] | None, str | None]:
        """``(jobs, etag)``; ``jobs`` is None when nothing changed since ``etag`` (HTTP 304)."""
        headers = {"If-None-Match": etag} if etag else {}
        response = await self._request("GET", "jobs", params={"active": "true"}, headers=headers)
        if response.status_code == 304:
            return None, etag
        response.raise_for_status()
        return response.json(), response.headers.get("etag")

    async def recent(
        self, limit: int = 10, *, states: list[str] | None = None
    ) -> list[dict[str, Any]]:
        params: list[tuple[str, str]] = [("limit", str(limit))]
        params += [("state", s) for s in states or []]
        response = await self._request("GET", "jobs", params=params)
        response.raise_for_status()
        return list(response.json())

    async def create(
        self, job_type: str, params: dict[str, Any], *, idempotency_key: str | None = None
    ) -> dict[str, Any]:
        """Queue a job. Raises ``httpx.HTTPStatusError`` when refused (403 not allowed, 409 name in use, 422
        invalid parameters, 429 too many unfinished jobs)."""
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else {}
        response = await self._request(
            "POST", "jobs", json={"type": job_type, "params": params}, headers=headers
        )
        response.raise_for_status()
        return dict(response.json())

    async def cancel(self, job_id: str) -> dict[str, Any]:
        response = await self._request("POST", "jobs", job_id, "cancel")
        response.raise_for_status()
        return dict(response.json())

    async def replay(self, job_id: str) -> dict[str, Any]:
        response = await self._request("POST", "jobs", job_id, "replay")
        response.raise_for_status()
        return dict(response.json())
