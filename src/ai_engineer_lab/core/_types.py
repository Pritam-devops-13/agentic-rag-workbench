"""Tiny stdlib-only numeric type guards shared by ``core/`` and higher layers."""

from __future__ import annotations

from typing import Any, TypeGuard


def is_real_int(value: Any) -> TypeGuard[int]:
    """True for ``int`` values excluding ``bool`` (which subclasses ``int``)."""
    return isinstance(value, int) and not isinstance(value, bool)


def is_real_number(value: Any) -> TypeGuard[int | float]:
    """True for ``int`` or ``float`` values excluding ``bool``."""
    return isinstance(value, int | float) and not isinstance(value, bool)
