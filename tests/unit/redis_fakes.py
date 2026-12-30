"""An in-memory stand-in for the part of redis-py the budget tracker uses, sorted sets included.

Each command is atomic, as it is in Redis (a lock makes it so across the threads some tests use). ``eval`` models the one
admission script used by the tracker; integration tests execute the actual Lua against Redis.
"""

from __future__ import annotations

import threading
from typing import Any


class FakeRedis:
    def __init__(self) -> None:
        self.data: dict[str, int] = {}
        self.ttls: dict[str, int] = {}
        self.sets: dict[str, dict[str, float]] = {}  # sorted sets: member -> score
        self.calls: list[str] = []
        self._lock = threading.Lock()

    def get(self, key: str) -> Any:
        with self._lock:
            self.calls.append("get")
            return self.data.get(key)

    def incrby(self, key: str, amount: int) -> int:
        with self._lock:
            self.calls.append("incrby")
            self.data[key] = self.data.get(key, 0) + amount
            return self.data[key]

    def expire(self, key: str, seconds: int) -> None:
        with self._lock:
            self.calls.append("expire")
            self.ttls[key] = seconds

    def eval(self, script: str, numkeys: int, *keys_and_args: Any) -> list[int]:
        """Model the atomic admission script's contract under the same lock as every other command."""
        assert "atomic inflight admission v1" in script
        assert numkeys == 2 and len(keys_and_args) == 9
        inflight_key, usage_key, token = (str(value) for value in keys_and_args[:3])
        now, deadline = (float(value) for value in keys_and_args[3:5])
        key_ttl, max_concurrent, reserve_tokens, budget_limit = (
            int(value) for value in keys_and_args[5:]
        )
        with self._lock:
            self.calls.append("eval")
            used = self.data.get(usage_key, 0) if budget_limit >= 0 else 0
            if budget_limit >= 0 and used >= budget_limit:
                return [0, used, 0, 3]

            held = self.sets.get(inflight_key, {})
            expired = [member for member, score in held.items() if score <= now]
            for member in expired:
                del held[member]
            if inflight_key in self.sets and not held:
                del self.sets[inflight_key]

            active = len(held)
            others = max(active - 1, 0) if token in held else active
            if max_concurrent > 0 and others >= max_concurrent:
                return [0, used, others, 1]
            if budget_limit >= 0 and reserve_tokens > 0 and used + others * reserve_tokens >= budget_limit:
                return [0, used, others, 2]

            self.sets.setdefault(inflight_key, {})[token] = deadline
            self.ttls[inflight_key] = key_ttl
            return [1, used, others, 0]

    def zadd(self, key: str, mapping: dict[str, float], xx: bool = False, ch: bool = False) -> int:
        """ZADD, with the two options the tracker uses: ``xx`` (only update a member that exists, never add) and ``ch`` (count
        the members whose score changed, not only the ones added)."""
        with self._lock:
            self.calls.append("zadd")
            members = self.sets.get(key, {}) if xx else self.sets.setdefault(key, {})
            added = changed = 0
            for member, score in mapping.items():
                if member in members:
                    changed += members[member] != score
                    members[member] = score
                elif not xx:
                    members[member] = score
                    added += 1
            return added + changed if ch else added

    def zscore(self, key: str, member: str) -> float | None:
        with self._lock:
            self.calls.append("zscore")
            return self.sets.get(key, {}).get(member)

    def zrem(self, key: str, *members: str) -> int:
        with self._lock:
            self.calls.append("zrem")
            held = self.sets.get(key, {})
            removed = [member for member in members if held.pop(member, None) is not None]
            if key in self.sets and not self.sets[key]:
                del self.sets[key]
            return len(removed)

    def zcard(self, key: str) -> int:
        with self._lock:
            self.calls.append("zcard")
            return len(self.sets.get(key, {}))

    def zremrangebyscore(self, key: str, minimum: Any, maximum: Any) -> int:
        with self._lock:
            self.calls.append("zremrangebyscore")
            assert minimum == "-inf", "only the open lower bound is modelled"
            held = self.sets.get(key, {})
            gone = [member for member, score in held.items() if score <= float(maximum)]
            for member in gone:
                del held[member]
            if key in self.sets and not self.sets[key]:
                del self.sets[key]
            return len(gone)

    def running(self, key: str) -> int:
        """How many requests the sorted set at ``key`` holds (what a test asserts about; not a Redis command)."""
        return len(self.sets.get(key, {}))
