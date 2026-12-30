"""Helpers that make a timed-out integration test say *why*."""

from __future__ import annotations

import faulthandler
import sys


def dump_threads(reason: str) -> None:
    """Where every thread is, written to stderr (shown with a failing test): a job that does not finish is almost
    always one thread waiting on something, and this says on what."""
    print(f"\n=== thread dump: {reason} ===", file=sys.stderr)
    faulthandler.dump_traceback(file=sys.stderr, all_threads=True)
