"""HITL thread ownership, kept in the LangGraph store the API already opens.

A HITL thread id is just a UUID, so on its own it says nothing about who may
approve, inspect or rewind it. Ownership is recorded at propose time under the
caller's tenant namespace, which gives two properties for free:

* another tenant's thread is simply absent from the caller's namespace;
* no new tables or DDL: this reuses ``hitl_store_dependency`` (Postgres in the
  API, ``InMemoryStore`` in tests).

Threads proposed before this change have no ownership record and are treated
as not found (fail-closed) until backfilled.

These records are also the natural seed data for FGA relationship tuples later.
"""

from __future__ import annotations

from langgraph.store.base import BaseStore

_ROOT = ("authz", "hitl_thread_owners")


def _namespace(tenant_id: str) -> tuple[str, ...]:
    if not tenant_id or "." in tenant_id:
        # LangGraph store namespace labels may not be empty or contain periods.
        raise ValueError("tenant_id is not usable as a store namespace label")
    return (*_ROOT, tenant_id)


def record_thread_owner(store: BaseStore, *, tenant_id: str, thread_id: str, owner_id: str) -> None:
    store.put(_namespace(tenant_id), thread_id, {"owner_id": owner_id})


def get_thread_owner(store: BaseStore, *, tenant_id: str, thread_id: str) -> str | None:
    item = store.get(_namespace(tenant_id), thread_id)
    if item is None:
        return None
    owner = item.value.get("owner_id")
    return owner if isinstance(owner, str) and owner else None


def forget_thread_owner(store: BaseStore, *, tenant_id: str, thread_id: str) -> None:
    """Drop the ownership record of a deleted thread: from then on it is not found, like one that never existed."""
    store.delete(_namespace(tenant_id), thread_id)
