"""The tools an agent can call, audited: what each does beyond computing, and what a caller needs to use it.

The table below is written out longhand on purpose, like the role matrix in test_authz.py: adding a tool, or changing what one
does, has to be a visible change here, where someone has to say whether the tool needs a permission.
"""

from __future__ import annotations

import pytest

from ai_engineer_lab.authz.actions import Action
from ai_engineer_lab.authz.backend import ROLE_PERMISSIONS
from ai_engineer_lab.graphs.tools import TOOLS

pytestmark = pytest.mark.unit

# tool -> (effect, permission it needs)
AUDIT = {
    "calculator": ("local", None),  # a whitelisted arithmetic evaluator: no eval, nothing leaves, nothing is billed
    "date": ("local", None),  # today's date
    "lookup": ("local", None),  # a fixed dictionary of terms
    "web_search": ("external", "tool:web_search"),  # the question goes to the model provider; each search is billed
}


def test_every_tool_is_in_the_audit_and_the_audit_names_no_tool_that_is_gone() -> None:
    assert set(TOOLS) == set(AUDIT), "a tool was added or removed: audit it here (does it send text out or spend money?)"


@pytest.mark.parametrize("name", sorted(AUDIT))
def test_a_tool_is_declared_as_audited(name) -> None:
    effect, requires = AUDIT[name]

    assert (TOOLS[name].effect, TOOLS[name].requires) == (effect, requires)


@pytest.mark.parametrize("name", sorted(TOOLS))
def test_a_tool_with_an_external_effect_must_name_the_permission_it_needs(name) -> None:
    tool = TOOLS[name]

    assert (tool.effect == "external") == (tool.requires is not None)


@pytest.mark.parametrize("name", sorted(TOOLS))
def test_the_permission_a_tool_names_is_a_real_action_every_role_table_knows(name) -> None:
    requires = TOOLS[name].requires
    if requires is None:
        return

    action = Action(requires)  # a typo here is a ValueError, never a silent allow
    assert action in ROLE_PERMISSIONS["admin"] and action in ROLE_PERMISSIONS["member"]


@pytest.mark.parametrize("name", sorted(TOOLS))
def test_the_permission_a_tool_names_is_registered_where_the_request_asks_for_it(name) -> None:
    """If it were not, nobody would hold it (the safe way to fail) and the tool would silently vanish for everyone."""
    from ai_engineer_lab.api.agent_access import TOOL_ACTIONS

    requires = TOOLS[name].requires
    if requires is not None:
        assert TOOL_ACTIONS[requires] is Action(requires)
