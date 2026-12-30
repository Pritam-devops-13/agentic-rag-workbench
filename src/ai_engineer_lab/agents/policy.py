"""What the asker may do *now*, asked at the boundaries of a run; never part of the execution manifest.

The manifest (agents/manifest.py) freezes what a run is made of, so a promotion cannot change it half-way. Permission is
the opposite kind of fact: if an administrator revokes someone's access while a run is under way, the run must notice at its
next sensitive boundary, even though it still runs the version it started with. Version consistency and authorization
consistency are separate problems, so they are separate objects.

A boundary is a point where the run is about to do something the asker needs permission for: starting an agent step
(which includes arriving by a hand-off) and calling a tool. Each asks the policy and gets a ``Decision``:

* allowed: go on.
* denied: the asker may not; the run ends with a plain message.
* unverified: the policy could not find out (its source was unreachable). It is **not** allowed: the run ends too. A
  permission that cannot be checked is treated as a permission that is not held, never the reverse.

A policy must be cheap to ask: it is asked at every step. ``RefreshingPolicy`` is the usual shape: it asks its source
at most once per TTL, so the TTL is also the longest a revocation can go unnoticed.

A tool call needs the permission to run the agent that makes it and, for a tool that declares one (``Tool.requires``), the
tool's own permission. The tools offered to the model on a step are only those it may use, so a permission the asker never
held is not a mid-run failure; one lost after the offer stops the run at the call.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import Protocol

from ai_engineer_lab.graphs.tools import TOOLS

logger = logging.getLogger(__name__)

# The name the single-agent graph (graphs/agent.py) asks as. It is not an agent of the catalog and is not in any list of agents
# the asker may run, and it cannot be a catalog name (those match ``NAME_PATTERN``), so it is always allowed to run and only
# the permission of the tool it calls is asked.
BUILTIN_AGENT = "(built-in)"


@dataclass(frozen=True)
class Decision:
    allowed: bool
    # False: the policy could not tell. ``allowed`` is then False as well.
    verified: bool = True
    reason: str = ""

    @classmethod
    def allow(cls) -> Decision:
        return cls(True)

    @classmethod
    def deny(cls, reason: str = "") -> Decision:
        return cls(False, True, reason)

    @classmethod
    def unverified(cls, reason: str = "") -> Decision:
        return cls(False, False, reason)


class RunPolicy(Protocol):
    def authorize_agent(self, name: str) -> Decision:
        """May the asker run agent ``name`` now?"""
        ...

    def authorize_tool(self, agent: str, tool: str) -> Decision:
        """May ``agent`` call ``tool`` for the asker now?"""
        ...


@dataclass(frozen=True)
class Grants:
    """What the asker holds right now, as a source answers it.

    ``agents``: the agents they may run (None: every agent). ``permissions``: the tool permissions they hold, the values of
    ``authz.Action`` that a tool names in ``Tool.requires`` (None: not enforced, as for a run with no asker, such as an
    evaluation an administrator started)."""

    agents: frozenset[str] | None = None
    permissions: frozenset[str] | None = None

    @classmethod
    def of(cls, agents: Collection[str] | None = None, permissions: Collection[str] | None = None) -> Grants:
        return cls(
            None if agents is None else frozenset(agents),
            None if permissions is None else frozenset(permissions),
        )


def _agent_decision(grants: Grants, name: str) -> Decision:
    if name == BUILTIN_AGENT or grants.agents is None or name in grants.agents:
        return Decision.allow()
    return Decision.deny(f"agent {name!r} is not one the asker may run")


def _tool_decision(agent: Decision, grants: Grants, tool: str) -> Decision:
    """A tool call needs the permission to run the agent and, for a tool that declares one, the tool's own permission."""
    if not agent.allowed:
        return agent
    declared = TOOLS.get(tool)
    if declared is None:
        return Decision.deny(f"unknown tool {tool!r}")
    if declared.requires is None or grants.permissions is None or declared.requires in grants.permissions:
        return Decision.allow()
    return Decision.deny(f"the asker does not hold {declared.requires!r}, which tool {tool!r} needs")


class AllowListPolicy:
    """A fixed list of agents, as the request computed it (absent: every agent). It is what a run used before policies
    existed, and it still is the default: the list does not change while the run is under way. Tool permissions are not
    enforced (there is no asker to hold them)."""

    def __init__(self, allowed_agents: Collection[str] | None) -> None:
        self._grants = Grants.of(agents=allowed_agents)

    def authorize_agent(self, name: str) -> Decision:
        return _agent_decision(self._grants, name)

    def authorize_tool(self, agent: str, tool: str) -> Decision:
        return _tool_decision(self.authorize_agent(agent), self._grants, tool)


class RefreshingPolicy:
    """What the asker holds, asked of ``source`` again once the last answer is ``ttl_seconds`` old.

    ``source`` returns ``Grants`` or raises. When it raises, the policy does **not** go on with the last answer: that
    would be a permission nobody can confirm. It answers *unverified* until the source answers again, and the next
    question asks it again. So a revocation takes effect within ``ttl_seconds``, and an outage of the source stops the runs
    that reach a boundary after that instead of letting them go on unchecked.

    ``initial`` is an answer the caller has just obtained (the request already asked who may run what); it counts as fresh
    now, so a run does not ask the same question twice in its first second.
    """

    def __init__(
        self,
        source: Callable[[], Grants],
        *,
        ttl_seconds: float,
        clock: Callable[[], float] = time.monotonic,
        initial: Grants | None = None,
    ) -> None:
        if ttl_seconds < 0:
            raise ValueError("ttl_seconds must not be negative")
        self._source = source
        self._ttl = ttl_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._fresh_until = float("-inf")
        self._grants = Grants()
        if initial is not None:
            self._grants = initial
            self._fresh_until = clock() + ttl_seconds

    def _current(self) -> tuple[bool, Grants]:
        """(verified, grants)."""
        with self._lock:
            now = self._clock()
            if now < self._fresh_until:
                return True, self._grants
            try:
                found = self._source()
            except Exception as exc:
                logger.warning("permission source unavailable: %s", type(exc).__name__)
                self._fresh_until = float("-inf")
                return False, Grants()
            self._grants = found
            self._fresh_until = now + self._ttl
            return True, found

    def _decide(self, check: Callable[[Grants], Decision]) -> Decision:
        verified, grants = self._current()
        if not verified:
            return Decision.unverified("the permission source could not be reached")
        return check(grants)

    def authorize_agent(self, name: str) -> Decision:
        return self._decide(lambda grants: _agent_decision(grants, name))

    def authorize_tool(self, agent: str, tool: str) -> Decision:
        return self._decide(lambda grants: _tool_decision(_agent_decision(grants, agent), grants, tool))


class RefreshingAllowList(RefreshingPolicy):
    """``RefreshingPolicy`` over a source that answers only which agents the asker may run (None: every agent)."""

    def __init__(
        self,
        source: Callable[[], Collection[str] | None],
        *,
        ttl_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(lambda: Grants.of(agents=source()), ttl_seconds=ttl_seconds, clock=clock)
