"""Where a workspace's files live in the document bucket (docs/folder_watch.md).

workspaces/<tenant>/<workspace>/uploads/<sha256>/<file name>     originals of what was uploaded on the Documents screen
workspaces/<tenant>/<workspace>/watch/<file name>                administrators drop files here; they are indexed
workspaces/<tenant>/<workspace>/watch/.originals/<sha256>/<name> the originals of what the watcher indexed
"""

from __future__ import annotations

ROOT = "workspaces"
UPLOADS_SEGMENT = "uploads"
WATCH_SEGMENT = "watch"
ORIGINALS_SEGMENT = ".originals"


def workspace_prefix(tenant_id: str, project_id: str) -> str:
    return f"{ROOT}/{tenant_id}/{project_id}"


def uploads_folder(tenant_id: str, project_id: str) -> str:
    return f"{workspace_prefix(tenant_id, project_id)}/{UPLOADS_SEGMENT}"


def watch_folder(tenant_id: str, project_id: str) -> str:
    return f"{workspace_prefix(tenant_id, project_id)}/{WATCH_SEGMENT}"


def watch_originals_folder(tenant_id: str, project_id: str) -> str:
    return f"{watch_folder(tenant_id, project_id)}/{ORIGINALS_SEGMENT}"
