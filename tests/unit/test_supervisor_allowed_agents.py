"""The supervisor only routes and hands off to agents the asker may run (``allowed_agents``).

An administrator can put an agent in a workspace; someone without a role there must not reach it by asking for it, by letting
the supervisor choose, or by a hand-off from an agent they may run: delegation cannot take a question somewhere the asker
could not have gone directly.
"""

from __future__ import annotations

import pytest
from test_supervisor import ANSWER, FakeCatalog, Script, agent, handoff, run

pytestmark = pytest.mark.unit


def test_a_requested_agent_the_asker_may_not_run_is_not_run_and_no_model_is_asked() -> None:
    script = Script()
    final = run(
        FakeCatalog(agent("billing"), agent("payroll")),
        script,
        requested_agent="payroll",
        allowed_agents=["billing"],
    )
    assert final["final_answer"] == "Agent 'payroll' is not available."
    assert script.prompts == []
    assert "chain" not in final


def test_the_supervisor_model_is_not_shown_an_agent_the_asker_may_not_run() -> None:
    script = Script('{"agent": "billing"}', ANSWER)
    final = run(
        FakeCatalog(agent("billing"), agent("support"), agent("payroll")),
        script,
        allowed_agents=["billing", "support"],
    )
    assert final["chain"] == ["billing"]
    selection = script.prompts[0]
    assert "- billing:" in selection and "- support:" in selection
    assert "payroll" not in selection


def test_a_choice_of_an_agent_the_asker_may_not_run_is_refused_like_an_unknown_one() -> None:
    script = Script('{"agent": "payroll"}', '{"agent": "billing"}', ANSWER)
    final = run(
        FakeCatalog(agent("billing"), agent("support"), agent("payroll")),
        script,
        allowed_agents=["billing", "support"],
    )
    assert final["chain"] == ["billing"]
    assert "'payroll' is not one of: billing, support" in script.prompts[1]


def test_only_one_runnable_agent_is_used_without_asking_the_model_to_choose() -> None:
    script = Script(ANSWER)
    final = run(FakeCatalog(agent("billing"), agent("payroll")), script, allowed_agents=["billing"])
    assert final["chain"] == ["billing"]
    assert len(script.prompts) == 1  # the answer; nothing was asked to choose


def test_a_hand_off_target_the_asker_may_not_run_is_neither_offered_nor_accepted() -> None:
    catalog = FakeCatalog(
        agent("front", handoffs=["billing", "payroll"], handoff_mode="model"),
        agent("billing", description="Billing specialist"),
        agent("payroll", description="Payroll specialist"),
    )
    script = Script(handoff("payroll", "salary question"), ANSWER)
    final = run(catalog, script, requested_agent="front", allowed_agents=["front", "billing"])
    assert final["chain"] == ["front"]
    assert "- billing: Billing specialist" in script.prompts[0]
    assert "payroll" not in script.prompts[0].replace("Payroll", "")
    assert "'payroll' is not one of: billing" in script.prompts[1]


def test_a_fixed_hand_off_to_an_agent_the_asker_may_not_run_ends_with_the_agents_own_answer() -> (
    None
):
    catalog = FakeCatalog(
        agent("draft", handoffs=["review"], handoff_mode="fixed"), agent("review")
    )
    final = run(catalog, Script(ANSWER), requested_agent="draft", allowed_agents=["draft"])
    assert final["chain"] == ["draft"] and final["final_answer"] == "42"
    assert any("fixed hand-off to 'review' is not possible" in line for line in final["trace"])


def test_a_hand_off_the_asker_may_follow_still_works() -> None:
    catalog = FakeCatalog(
        agent("front", handoffs=["billing"], handoff_mode="model"), agent("billing")
    )
    final = run(
        catalog,
        Script(handoff("billing"), ANSWER),
        requested_agent="front",
        allowed_agents=["front", "billing"],
    )
    assert final["chain"] == ["front", "billing"]


def test_no_filter_means_every_agent_as_before() -> None:
    catalog = FakeCatalog(
        agent("front", handoffs=["payroll"], handoff_mode="model"), agent("payroll")
    )
    final = run(catalog, Script(handoff("payroll"), ANSWER), requested_agent="front")
    assert final["chain"] == ["front", "payroll"]


def test_an_empty_allowed_list_runs_nothing() -> None:
    script = Script()
    final = run(FakeCatalog(agent("billing")), script, allowed_agents=[])
    assert final["final_answer"] == "No agents are available to answer this question."
    assert script.prompts == []
