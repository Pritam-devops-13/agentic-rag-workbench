"""Run MLflow calls that fetch on their own worker threads inside one organization's workspace.

The API holds an organization's workspace in a context variable, which is enough for MLflow calls
made on the request's own thread. Some calls (``mlflow.genai.evaluate``, and the trace fetch inside
``search_traces``) hand work to threads they create themselves, and a context variable does not reach
those threads: they use the process-wide ``MLFLOW_WORKSPACE`` setting instead, which is the default
workspace when unset, so the data is "not found".

``process_wide_workspace`` sets that setting for the duration of one short call and restores it. A
lock keeps two organizations from overlapping, so use it only around such calls, never around a
stream. The gateway already allows one ``/eval`` request at a time.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext

from mlflow.utils.workspace_context import WorkspaceContext

_LOCK = threading.RLock()


@contextmanager
def process_wide_workspace(workspace: str | None) -> Iterator[None]:
    """Hold ``workspace`` process-wide (``None`` = the default workspace) under the shared lock."""
    with _LOCK, WorkspaceContext(workspace) if workspace else nullcontext():
        yield
