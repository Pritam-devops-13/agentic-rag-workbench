"""What is waiting in the SeaweedFS inbox, and which of it has stopped changing.

Layout: ``<prefix><tenant_id>/<workspace id>/watch/<file name>``, for example
``workspaces/org_01ABC/3f2a9c/watch/handbook.pdf``. The tenant and the workspace are taken from the key, so whoever may
write to the bucket decides which organization and workspace a document belongs to; nothing else in the key is accepted
(no deeper sub-folders, which also keeps the originals the app stores under ``watch/.originals/`` out of the scan, and
the old ``inbox/<tenant>/<file>`` layout is ignored).

An S3 object appears only when its upload is complete, so a half-copied file cannot be listed; the settle wait is
kept as a safeguard (for example for a client that writes through the filer in several steps).
"""

from __future__ import annotations

import contextlib
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from ai_engineer_lab.rag.documents import SUPPORTED_DOCUMENT_SUFFIXES
from ai_engineer_lab.rag.workspace_folders import WATCH_SEGMENT

# What editors, browsers and copy tools leave next to a file while it is still being written.
TEMP_SUFFIXES = (".part", ".partial", ".tmp", ".crdownload", ".download", ".swp", "~")
TEMP_PREFIXES = ("~$", ".")
_TENANT = re.compile(r"[A-Za-z0-9_.-]{1,128}")
_PROJECT = re.compile(r"[A-Za-z0-9_-]{1,64}")
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_FORBIDDEN_NAME_CHARS = ("\0", "\r", "\n")


def _normalize_prefix(prefix: str) -> str:
    """Ensure a non-empty bucket prefix ends with '/' so segment boundaries match cleanly."""
    if prefix and not prefix.endswith("/"):
        return f"{prefix}/"
    return prefix


@dataclass(frozen=True)
class Entry:
    key: str  # the full object key: what the ledger calls the path
    tenant_id: str
    project_id: str  # the workspace whose watch folder holds it
    filename: str
    size_bytes: int
    mtime_ns: int  # LastModified in nanoseconds: a re-upload of the same key changes it


class ObjectGone(Exception):
    """The object was removed or replaced between the listing and the read."""


class Source(Protocol):
    def list(self) -> list[Entry]: ...

    def read(self, entry: Entry) -> bytes: ...


def is_candidate(name: str) -> bool:
    """A file the pipeline could index: a supported type that is not a temporary, hidden, or control-char name."""
    if any(ch in name for ch in _FORBIDDEN_NAME_CHARS):
        return False
    lowered = name.lower()
    if lowered.startswith(TEMP_PREFIXES) or lowered.endswith(TEMP_SUFFIXES):
        return False
    return Path(lowered).suffix in SUPPORTED_DOCUMENT_SUFFIXES


def parse_key(key: str, prefix: str) -> tuple[str, str, str] | None:
    """``(tenant_id, project_id, filename)`` for a key of exactly the shape ``<prefix><tenant>/<workspace>/watch/<file>``,
    else None."""
    normalized_prefix = _normalize_prefix(prefix)
    if not key.startswith(normalized_prefix):
        return None
    parts = key[len(normalized_prefix) :].split("/")
    if len(parts) != 4:
        return None
    tenant_id, project_id, folder, filename = parts
    if (
        folder != WATCH_SEGMENT
        or tenant_id in {".", ".."}
        or not _TENANT.fullmatch(tenant_id)
        or not _PROJECT.fullmatch(project_id)
        or not is_candidate(filename)
    ):
        return None
    return tenant_id, project_id, filename


def _ns(value: datetime) -> int:
    """Convert a datetime to exact integer Unix nanoseconds without float64 precision loss."""
    aware = value.astimezone(UTC) if value.tzinfo is not None else value.replace(tzinfo=UTC)
    delta = aware - _EPOCH
    return (delta.days * 86_400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1_000


class S3Source:
    def __init__(self, client: Any, bucket: str, prefix: str) -> None:
        self._client = client
        self._bucket = bucket
        self._prefix = _normalize_prefix(prefix)

    def list(self) -> list[Entry]:
        entries: list[Entry] = []
        pages = self._client.get_paginator("list_objects_v2").paginate(
            Bucket=self._bucket, Prefix=self._prefix
        )
        for page in pages:
            for item in page.get("Contents", []):
                parsed = parse_key(item["Key"], self._prefix)
                if parsed is None:
                    continue
                entries.append(
                    Entry(
                        item["Key"],
                        parsed[0],
                        parsed[1],
                        parsed[2],
                        int(item["Size"]),
                        _ns(item["LastModified"]),
                    )
                )
        return sorted(entries, key=lambda entry: entry.key)

    def read(self, entry: Entry) -> bytes:
        """The object's bytes, only if it is still the one that was listed (same size and modification time)."""
        from botocore.exceptions import ClientError  # type: ignore[import-untyped]

        try:
            response = self._client.get_object(Bucket=self._bucket, Key=entry.key)
        except ClientError as exc:
            code = str((exc.response.get("Error") or {}).get("Code"))
            if code in ("NoSuchKey", "404", "NotFound"):
                raise ObjectGone(entry.key) from exc
            raise
        with contextlib.closing(response["Body"]) as body:
            content_length = response.get("ContentLength")
            if content_length is not None and int(content_length) != entry.size_bytes:
                raise ObjectGone(entry.key)
            last_modified = response.get("LastModified")
            if last_modified is None or _ns(last_modified) != entry.mtime_ns:
                raise ObjectGone(entry.key)
            content = bytes(body.read(entry.size_bytes + 1))
        if len(content) != entry.size_bytes:
            raise ObjectGone(entry.key)
        return content


class SettleTracker:
    """Reports an object only after its size and modification time have not changed for ``settle_seconds``.

    The clock is in memory: after a restart every object waits one settle period again, which costs nothing for
    objects the ledger already knows (they are skipped without being read).
    """

    def __init__(self, settle_seconds: float, clock: Callable[[], float] = time.monotonic) -> None:
        self._settle = settle_seconds
        self._clock = clock
        self._stable_since: dict[str, tuple[int, int, float]] = {}

    def observe(self, entries: list[Entry]) -> list[Entry]:
        now = self._clock()
        present = {entry.key for entry in entries}
        for key in set(self._stable_since) - present:
            del self._stable_since[key]
        ready: list[Entry] = []
        for entry in entries:
            known = self._stable_since.get(entry.key)
            if known is None or known[:2] != (entry.size_bytes, entry.mtime_ns):
                known = (entry.size_bytes, entry.mtime_ns, now)
                self._stable_since[entry.key] = known
            if now - known[2] >= self._settle:
                ready.append(entry)
        return ready

    def restart(self, key: str) -> None:
        """Start the wait over for one object (it changed while it was being read)."""
        self._stable_since.pop(key, None)
