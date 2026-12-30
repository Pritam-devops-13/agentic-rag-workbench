"""Shared FastAPI path/query identifier types and small input-validation helpers."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated

from fastapi import HTTPException
from fastapi import Path as FastAPIPath

ID_PATTERN = r"^[A-Za-z0-9_\-]{1,64}$"
GROUP_ID_PATTERN = r"^group_[A-Za-z0-9]{1,64}$"
HEX_ID_32_PATTERN = r"^[0-9a-f]{32}$"
REQUEST_ID_PATTERN = r"^req_[0-9a-f]{16}$"
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^.@\s]+(?:\.[^.@\s]+)+$")

UserId = Annotated[str, FastAPIPath(pattern=ID_PATTERN)]
ProjectId = Annotated[str, FastAPIPath(pattern=ID_PATTERN)]
GroupId = Annotated[str, FastAPIPath(pattern=GROUP_ID_PATTERN)]
HexId32 = Annotated[str, FastAPIPath(pattern=HEX_ID_32_PATTERN)]


def sanitize_upload_filename(raw: str | None) -> str:
    """Return only the basename of an uploaded filename, stripping both POSIX and Windows separators."""
    return Path((raw or "").replace("\\", "/")).name


def confirm_matching_name(name: str, confirm: str, kind: str) -> None:
    """Require destructive deletes to echo the resource's exact name via ``?confirm=<name>``."""
    if confirm != name:
        raise HTTPException(
            status_code=422,
            detail=f"Add ?confirm=<the {kind}'s name> to delete it; this cannot be undone.",
        )
