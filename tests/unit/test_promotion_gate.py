"""The evaluation gate on promoting an agent version (agents/evaluation.py: ``check_gate``; agents/admin.py: ``promote``).

Two halves: ``check_gate`` is pure and is tested on the evaluation views it is given; ``AgentAdmin.promote`` is tested on the
in-memory registry the admin tests use, for what it enforces, what it records and what it must never do (move the alias of a
version that was refused, gate a rollback, fail a promotion that already happened because its record could not be written).
"""

from __future__ import annotations

import json
import logging

import pytest
from test_agent_admin import ORG_A, PLATFORM, Registry, draft, refused

from ai_engineer_lab.agents import admin as admin_module
from ai_engineer_lab.agents import evaluation as ev
from ai_engineer_lab.agents.admin import (
    GATE_TAG,
    AgentAdmin,
    PromotionRecord,
    promotion_from_tag,
)
from ai_engineer_lab.agents.catalog import AgentCatalog
from ai_engineer_lab.agents.evaluation import GatePolicy, check_gate
from ai_engineer_lab.agents.manifest import agent_config
from ai_engineer_lab.core.config import get_settings

pytestmark = pytest.mark.unit

STAGE = {"agent_step": "v2"}


def row(score, *, failed=False):
    return {
        "question": "q", "version": 1, "answer": "a", "tokens": 10, "steps": 3,
        "failed": failed, "error": "boom" if failed else "", "score": score,
        "label": "pass", "rationale": "",
    }  # fmt: skip


def view(
    candidate=None,
    baseline=None,
    *,
    baseline_version=1,
    live_version=1,
    stage=STAGE,
    version=2,
    planned=None,
    config=None,
    current_config=None,
):
    """An evaluation of ``version`` as the admin would read it back from the tag."""
    candidate = [row(0.9)] * 6 if candidate is None else candidate
    summary = ev.build_summary(
        agent="billing",
        version=version,
        baseline_version=baseline_version,
        candidate_rows=candidate,
        baseline_rows=[row(0.7)] * 6 if baseline is None else baseline,
        planned=planned or len(candidate),
        provenance={"prompt.agent_step": "v2"},
        run_id="run-1",
        job_id="job-1",
        config=config,
    )
    return ev.view_from_tag(
        ev.to_tag(summary),
        version=version,
        live_version=live_version,
        current_stage=stage,
        current_config=current_config,
    )


# ── check_gate ───────────────────────────────────────────────────────────────


def test_a_version_with_no_evaluation_does_not_pass() -> None:
    result = check_gate(None)

    assert not result.passed and result.reasons == ("It has not been evaluated.",)


def test_a_version_that_beat_the_live_one_on_enough_questions_passes() -> None:
    result = check_gate(view())

    assert result.passed and result.reasons == ()


def test_a_version_with_no_live_version_to_compare_with_passes_on_its_own_score() -> None:
    alone = view(baseline_version=None, live_version=None)
    assert alone.baseline is None

    assert check_gate(alone).passed


def test_an_average_below_the_floor_does_not_pass_even_if_it_beats_the_live_version() -> None:
    result = check_gate(view([row(0.5)] * 6, [row(0.3)] * 6))

    assert not result.passed and result.reasons == (
        "The average score is 0.50; at least 0.60 is needed.",
    )


def test_a_drop_of_exactly_the_allowance_passes_and_more_does_not() -> None:
    assert check_gate(
        view([row(0.75)] * 6, [row(0.8)] * 6)
    ).passed  # 0.05 below: the most that is let through

    result = check_gate(view([row(0.7)] * 6, [row(0.8)] * 6))  # 0.10 below

    assert not result.passed
    assert (
        "0.10 below the live version's" in result.reasons[0]
        and "more than 0.05 is refused" in result.reasons[0]
    )


def test_more_failures_than_the_live_version_does_not_pass_even_when_the_average_holds() -> None:
    candidate = [row(0.95)] * 9 + [row(0.0, failed=True)]  # mean 0.855
    baseline = [row(0.8)] * 10  # no failures

    result = check_gate(view(candidate, baseline))

    assert not result.passed
    assert result.reasons == ("It failed on 1 question(s); the live version failed on 0.",)


def test_too_few_questions_do_not_pass() -> None:
    result = check_gate(view([row(0.9)] * 3, [row(0.7)] * 3))

    assert not result.passed and result.reasons == (
        "Only 3 question(s) were run; at least 5 are needed.",
    )


def test_answers_that_could_not_be_scored_do_not_pass() -> None:
    result = check_gate(view([row(None)] * 6, [row(0.7)] * 6))

    assert not result.passed and "None of the answers could be scored." in result.reasons


def test_an_evaluation_the_world_has_moved_on_from_does_not_pass() -> None:
    # Measured against version 1, which is no longer live; and against a stage prompt that has since changed.
    result = check_gate(view(live_version=3, stage={"agent_step": "v3"}))

    assert not result.passed
    assert any("Version 3 is live now" in r for r in result.reasons)
    assert any("agent_step was v2" in r for r in result.reasons)
    assert all(r.startswith("The evaluation is out of date: ") for r in result.reasons)


def test_every_reason_is_listed_not_only_the_first() -> None:
    result = check_gate(view([row(0.3), row(0.0, failed=True)], [row(0.8)] * 2))

    assert (
        len(result.reasons) == 4
    )  # too few, below the floor, below the live version, more failures


def test_the_figures_are_the_policys() -> None:
    lenient = GatePolicy(min_score=0.2, max_drop=0.5, min_questions=1)
    weak = view([row(0.4)] * 2, [row(0.7)] * 2)

    assert not check_gate(weak).passed
    assert check_gate(weak, lenient).passed


# ── what the agent ran under ─────────────────────────────────────────────────

CONFIG = {"model": "model-a", "spec": "s1", "tools": {"calculator": "t1", "web_search": "t2"}, "code": "abc1234"}


def changed(**over):
    return {**CONFIG, **over}


def test_an_evaluation_that_ran_under_what_the_agent_runs_under_now_is_current() -> None:
    result = view(config=CONFIG, current_config=dict(CONFIG))

    assert result.out_of_date == [] and check_gate(result).passed


@pytest.mark.parametrize(
    ("now", "says"),
    [
        (changed(model="model-b"), "model-a and the agent runs on model-b"),
        (changed(spec="s2"), "definition is not the one that was measured"),
        (changed(tools={"calculator": "t9", "web_search": "t2"}), "tool calculator was changed"),
        (changed(tools={"calculator": "t1"}), "tool web_search was available when this was measured and is not now"),
        (changed(tools={**CONFIG["tools"], "clock": "t3"}), "tool clock was not available when this was measured"),
    ],
    ids=["model", "definition", "tool changed", "tool removed", "tool added"],
)
def test_a_change_of_model_definition_or_tool_makes_the_evaluation_out_of_date_and_blocks_the_gate(now, says) -> None:
    result = view(config=CONFIG, current_config=now)

    assert any(says in note for note in result.out_of_date)
    gate = check_gate(result)
    assert not gate.passed and any("out of date" in reason and says in reason for reason in gate.reasons)


def test_a_new_code_revision_alone_is_a_warning_and_the_gate_still_passes() -> None:
    result = view(config=CONFIG, current_config=changed(code="def5678"))

    assert result.out_of_date == [] and check_gate(result).passed
    assert any("abc1234" in w and "def5678" in w for w in result.warnings)


@pytest.mark.parametrize("code", ["unknown", None, ""])
def test_a_code_revision_that_is_not_known_on_either_side_says_nothing(code) -> None:
    assert view(config=changed(code=code), current_config=changed(code="def5678")).warnings == []
    assert view(config=CONFIG, current_config=changed(code=code)).warnings == []


def test_an_evaluation_with_no_recorded_configuration_is_never_out_of_date_for_it() -> None:
    result = view(config=None, current_config=changed(model="model-b"))

    assert result.out_of_date == [] and check_gate(result).passed


def test_a_version_whose_configuration_cannot_be_read_now_is_compared_on_nothing() -> None:
    assert view(config=CONFIG, current_config=None).out_of_date == []


def test_several_differences_are_all_listed() -> None:
    result = view(config=CONFIG, current_config=changed(model="model-b", spec="s2"))

    assert len(result.out_of_date) == 2


def test_the_recorded_configuration_does_not_push_the_summary_over_the_tag_limit() -> None:
    tools = {f"tool_{n:02d}": "0123456789ab" for n in range(12)}
    summary = ev.build_summary(
        agent="billing", version=2, baseline_version=1, candidate_rows=[row(0.9)] * 6, baseline_rows=[row(0.7)] * 6,
        planned=6, provenance={"prompt.agent_step": "v2", "prompt.router": "v1"}, run_id="r", job_id="j",
        config={"model": "a-fairly-long-endpoint-name", "spec": "0123456789abcdef", "tools": tools, "code": "0123456789abcdef"},
    )  # fmt: skip

    raw = ev.to_tag(summary)

    assert len(raw) <= 2500 and json.loads(raw)["config"]["tools"] == tools


# ── promoting ────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def stage_prompts(monkeypatch) -> dict:
    """The stage prompts the evaluation was measured against; a test changes ``current`` to move them."""
    current = dict(STAGE)
    monkeypatch.setattr(admin_module, "current_stage_versions", lambda tenant: current)
    return current


@pytest.fixture
def reg() -> Registry:
    return Registry()


def make_admin(reg: Registry, mode: str) -> AgentAdmin:
    settings = get_settings().model_copy(
        update={
            "prompt_platform_workspace": PLATFORM,
            "prompt_cache_ttl_seconds": 30.0,
            "agent_promotion_gate": mode,
            "agent_gate_min_score": 0.6,
            "agent_gate_max_drop": 0.05,
            "agent_gate_min_questions": 5,
        }
    )
    return AgentAdmin(settings, AgentCatalog(settings, store=reg), reg, reg, git_sha="abc1234")


@pytest.fixture
def gated(reg) -> AgentAdmin:
    return make_admin(reg, "require_eval")


@pytest.fixture
def open_admin(reg) -> AgentAdmin:
    return make_admin(reg, "warn")


def staged(admin: AgentAdmin, versions: int = 1) -> None:
    """An agent with its first version live and ``versions`` more written after it (the newest is on staging)."""
    admin.create(ORG_A, "billing", draft())
    for n in range(versions):
        admin.add_version(
            ORG_A, "billing", draft(instructions=f"You handle billing, take {n + 2}.")
        )


def evaluate(
    reg: Registry, version: int, *, mean=0.9, baseline=0.7, n=6, baseline_version=1, config=None
) -> None:
    """Put an evaluation on ``version``, as the evaluation job does."""
    summary = ev.build_summary(
        agent="billing",
        version=version,
        baseline_version=baseline_version,
        candidate_rows=[row(mean)] * n,
        baseline_rows=[row(baseline)] * n,
        planned=n,
        provenance={"prompt.agent_step": "v2"},
        run_id="run-1",
        job_id="job-1",
        config=config,
    )
    reg.set_version_tag(ORG_A, "billing", version, ev.SUMMARY_TAG, ev.to_tag(summary))


def record_of(reg: Registry, version: int) -> dict | None:
    raw = reg.version_tags(ORG_A, "billing")[version].get(GATE_TAG)
    return json.loads(raw) if raw else None


def live(reg: Registry) -> int:
    return reg.alias(ORG_A, "billing", "production")


def test_with_the_gate_off_a_version_is_promoted_as_before_and_the_record_says_what_the_gate_would_have_said(
    reg, open_admin
) -> None:
    staged(open_admin)

    open_admin.promote(ORG_A, "billing", 2, actor="u1")

    assert live(reg) == 2
    record = record_of(reg, 2)
    assert (record["outcome"], record["mode"], record["by"]) == ("ungated", "warn", "u1")
    assert record["reasons"] == [
        "It has not been evaluated."
    ]  # what turning the gate on would have said


def test_an_override_reason_given_with_the_gate_off_is_not_needed_and_not_kept(
    reg, open_admin
) -> None:
    staged(open_admin)

    open_admin.promote(ORG_A, "billing", 2, actor="u1", override_reason="shipping it anyway")

    assert "override_reason" not in record_of(reg, 2)


def test_with_the_gate_on_a_version_with_no_evaluation_is_refused_and_nothing_moves(
    reg, gated
) -> None:
    staged(gated)

    message = refused(lambda: gated.promote(ORG_A, "billing", 2, actor="u1"), 409)

    assert "Version 2 cannot be promoted yet" in message and "It has not been evaluated." in message
    assert "override reason" in message  # it says what to do next
    assert live(reg) == 1 and reg.alias(ORG_A, "billing", "staging") == 2  # the alias did not move
    assert record_of(reg, 2) is None  # and nothing was written


def test_with_the_gate_on_a_good_evaluation_promotes_and_is_recorded_as_passed(reg, gated) -> None:
    staged(gated)
    evaluate(reg, 2)

    gated.promote(ORG_A, "billing", 2, actor="u1")

    assert live(reg) == 2
    record = record_of(reg, 2)
    assert (record["outcome"], record["mode"], record["by"], record["reasons"]) == (
        "passed",
        "require_eval",
        "u1",
        [],
    )
    assert "at" in record and record["v"] == 1


def test_a_reason_nobody_needed_is_not_kept_when_the_version_passes(reg, gated) -> None:
    staged(gated)
    evaluate(reg, 2)

    gated.promote(ORG_A, "billing", 2, actor="u1", override_reason="just in case")

    assert record_of(reg, 2)["outcome"] == "passed" and "override_reason" not in record_of(reg, 2)


def test_a_version_that_fails_the_gate_is_promoted_with_a_reason_and_the_reason_is_the_record(
    reg, gated, caplog
) -> None:
    staged(gated)  # no evaluation at all
    caplog.set_level(logging.WARNING, logger=admin_module.logger.name)

    gated.promote(
        ORG_A,
        "billing",
        2,
        actor="u1",
        override_reason="  The old version is wrong about refunds.  ",
    )

    assert live(reg) == 2
    record = record_of(reg, 2)
    assert record["outcome"] == "overridden" and record["by"] == "u1"
    assert record["override_reason"] == "The old version is wrong about refunds."  # trimmed
    assert record["reasons"] == ["It has not been evaluated."]  # what it was let through despite
    assert any(
        "past the evaluation gate" in r.message and "u1" in r.message for r in caplog.records
    )


def test_a_reason_of_only_spaces_is_no_reason(reg, gated) -> None:
    staged(gated)

    refused(lambda: gated.promote(ORG_A, "billing", 2, actor="u1", override_reason="     "), 409)

    assert live(reg) == 1


def test_an_evaluation_gone_out_of_date_is_refused(reg, gated, stage_prompts) -> None:
    staged(gated)
    evaluate(reg, 2)
    stage_prompts["agent_step"] = "v3"  # a release since

    message = refused(lambda: gated.promote(ORG_A, "billing", 2, actor="u1"), 409)

    assert "out of date" in message and "agent_step was v2" in message
    assert live(reg) == 1


def measured_config(admin: AgentAdmin, version: int, **over) -> dict:
    """What the version runs under now, as the evaluation job records it, with ``over`` changed."""
    return {**agent_config(admin._catalog.get_version("billing", version, ORG_A), admin._settings), **over}


def test_an_evaluation_measured_on_another_model_than_the_agent_runs_on_now_is_refused(reg, gated) -> None:
    staged(gated)
    evaluate(reg, 2, config=measured_config(gated, 2, model="the-model-it-was-measured-on"))

    message = refused(lambda: gated.promote(ORG_A, "billing", 2, actor="u1"), 409)

    assert "out of date" in message and "the-model-it-was-measured-on" in message
    assert live(reg) == 1


def test_changing_the_default_model_after_the_evaluation_makes_it_out_of_date(reg, gated) -> None:
    staged(gated)
    evaluate(reg, 2, config=measured_config(gated, 2))
    assert gated.promote  # the evaluation matches now
    gated._settings = gated._settings.model_copy(update={"llm_model": "the-new-default"})

    message = refused(lambda: gated.promote(ORG_A, "billing", 2, actor="u1"), 409)

    assert "the-new-default" in message and live(reg) == 1


def test_an_agent_that_names_its_own_model_is_not_made_stale_by_a_new_default(reg, gated) -> None:
    gated.create(ORG_A, "billing", draft(model="fast-model"))
    gated.add_version(ORG_A, "billing", draft(instructions="Take 2.", model="fast-model"))
    gated._settings = gated._settings.model_copy(update={"llm_endpoints": ["fast-model"]})
    evaluate(reg, 2, config=measured_config(gated, 2))
    gated._settings = gated._settings.model_copy(update={"llm_model": "the-new-default"})

    gated.promote(ORG_A, "billing", 2, actor="u1")

    assert live(reg) == 2


def test_a_new_code_revision_does_not_block_a_promotion_but_the_screen_says_so(reg, gated, monkeypatch) -> None:
    monkeypatch.setenv("GIT_SHA", "a-newer-build")
    staged(gated)
    evaluate(reg, 2, config=measured_config(gated, 2, code="an-older-build"))

    gated.promote(ORG_A, "billing", 2, actor="u1")

    assert live(reg) == 2
    version = next(v for v in gated.detail(ORG_A, "billing").versions if v.version == 2)
    assert version.evaluation and any("an-older-build" in w for w in version.evaluation.warnings)


def test_the_versions_list_shows_a_changed_model_as_out_of_date(reg, gated) -> None:
    staged(gated)
    evaluate(reg, 2, config=measured_config(gated, 2, model="the-model-it-was-measured-on"))

    version = next(v for v in gated.detail(ORG_A, "billing").versions if v.version == 2)

    assert version.evaluation and any("the-model-it-was-measured-on" in n for n in version.evaluation.out_of_date)
    assert version.gate and not version.gate.passed


def test_a_version_the_catalog_cannot_read_is_gated_on_its_other_evidence(reg, gated, monkeypatch) -> None:
    staged(gated)
    evaluate(reg, 2, config=measured_config(gated, 2, model="elsewhere"))
    monkeypatch.setattr(gated._catalog, "get_version", lambda *a, **k: (_ for _ in ()).throw(KeyError("gone")))

    assert gated._current_config(ORG_A, "billing", 2) is None


def test_a_worse_version_is_refused_with_the_figures(reg, gated) -> None:
    staged(gated)
    evaluate(reg, 2, mean=0.7, baseline=0.9)

    message = refused(lambda: gated.promote(ORG_A, "billing", 2, actor="u1"), 409)

    assert "0.20 below the live version's" in message


def test_rolling_back_is_never_gated_and_does_not_overwrite_how_the_older_version_went_live(
    reg, gated, caplog
) -> None:
    staged(gated)
    gated.promote(
        ORG_A, "billing", 2, actor="u1", override_reason="Needed for the launch tomorrow."
    )
    first = record_of(reg, 2)
    caplog.set_level(logging.INFO, logger=admin_module.logger.name)

    gated.promote(
        ORG_A, "billing", 1, actor="u2"
    )  # no evaluation, no reason: a rollback needs neither

    assert live(reg) == 1
    assert (
        record_of(reg, 1)["outcome"] == "created"
    )  # nothing was written for the rollback: v1 keeps how it went live...
    assert record_of(reg, 2) == first  # ...and so does v2
    assert any(
        "made live again" in r.message and "u2" in r.message for r in caplog.records
    )  # it is in the log


def test_promoting_the_version_that_is_already_live_changes_no_record(reg, gated) -> None:
    staged(gated)
    gated.promote(
        ORG_A, "billing", 2, actor="u1", override_reason="Needed for the launch tomorrow."
    )
    first = record_of(reg, 2)

    gated.promote(ORG_A, "billing", 2, actor="u2")

    assert live(reg) == 2 and record_of(reg, 2) == first


def test_a_promotion_whose_record_cannot_be_written_still_happened(reg, gated, caplog) -> None:
    staged(gated)
    evaluate(reg, 2)
    caplog.set_level(logging.WARNING, logger=admin_module.logger.name)

    def broken(tenant_id, name, version, key, value):
        raise ConnectionError("registry went away")

    reg.set_version_tag = broken  # type: ignore[method-assign]

    detail = gated.promote(ORG_A, "billing", 2, actor="u1")  # does not raise

    assert live(reg) == 2 and [v.version for v in detail.versions if v.production] == [2]
    assert any("is live, but its promotion record" in r.message for r in caplog.records)


def test_the_first_version_of_an_agent_goes_live_without_the_gate(reg, gated) -> None:
    detail = gated.create(ORG_A, "billing", draft())

    assert live(reg) == 1 and detail.versions[0].production


def test_the_gate_is_not_asked_of_a_version_that_does_not_exist(gated) -> None:
    staged(gated)

    refused(lambda: gated.promote(ORG_A, "billing", 9, actor="u1"), 404)


# ── what counts as a rollback ────────────────────────────────────────────────


def test_a_version_that_was_never_live_is_not_a_rollback_just_because_it_is_older(
    reg, gated
) -> None:
    staged(gated, versions=2)  # v1 live; v2 and v3 written, never live
    evaluate(reg, 3)
    gated.promote(ORG_A, "billing", 3, actor="u1")  # v3 passes and goes live
    assert live(reg) == 3

    message = refused(
        lambda: gated.promote(ORG_A, "billing", 2, actor="u1"), 409
    )  # older than v3, never live, never evaluated

    assert admin_module.NOT_A_ROLLBACK in message and "It has not been evaluated." in message
    assert live(reg) == 3 and record_of(reg, 2) is None


def test_such_a_version_can_still_go_live_with_a_good_evaluation_or_a_reason(reg, gated) -> None:
    staged(gated, versions=2)
    evaluate(reg, 3)
    gated.promote(ORG_A, "billing", 3, actor="u1")
    evaluate(reg, 2, baseline_version=3)

    gated.promote(ORG_A, "billing", 2, actor="u1")  # evaluated against the live v3 and good enough

    assert live(reg) == 2 and record_of(reg, 2)["outcome"] == "passed"
    gated.promote(
        ORG_A, "billing", 1, actor="u1"
    )  # v1 was live before and is older: a rollback, nothing asked
    assert live(reg) == 1


def test_going_forward_again_to_a_version_that_was_rolled_back_is_gated_again(reg, gated) -> None:
    staged(gated, versions=2)
    gated.promote(
        ORG_A, "billing", 3, actor="u1", override_reason="Needed for the launch tomorrow."
    )
    gated.promote(ORG_A, "billing", 1, actor="u1")  # v3 is rolled back, perhaps because it was bad

    message = refused(lambda: gated.promote(ORG_A, "billing", 3, actor="u1"), 409)

    assert (
        "It has not been evaluated." in message
    )  # having been live once does not exempt a move forward
    assert live(reg) == 1


def test_a_version_that_was_live_before_records_existed_needs_a_reason_once(reg, gated) -> None:
    staged(gated)
    gated.promote(
        ORG_A, "billing", 2, actor="u1", override_reason="Needed for the launch tomorrow."
    )
    reg._data[(reg._ws(ORG_A), "billing")][1][1].pop(GATE_TAG)  # v1 as an older release left it

    refused(lambda: gated.promote(ORG_A, "billing", 1, actor="u2"), 409)
    gated.promote(
        ORG_A,
        "billing",
        1,
        actor="u2",
        override_reason="Back to the last version that was known to work.",
    )

    assert (
        live(reg) == 1 and record_of(reg, 1)["outcome"] == "overridden"
    )  # and from now on it has a record


def test_the_first_version_of_an_agent_is_recorded_as_created_by_whoever_made_it(
    reg, gated, open_admin
) -> None:
    gated.create(ORG_A, "billing", draft(), actor="u1")
    open_admin.create(ORG_A, "support", draft(), actor="u2")

    first, other = record_of(reg, 1), json.loads(reg.version_tags(ORG_A, "support")[1][GATE_TAG])
    assert (first["outcome"], first["by"], first["mode"]) == ("created", "u1", "require_eval")
    assert (other["outcome"], other["by"], other["mode"]) == ("created", "u2", "warn")


def test_the_detail_gates_an_older_never_live_version_and_not_one_that_was_live(reg, gated) -> None:
    staged(gated, versions=2)
    evaluate(reg, 3)
    gated.promote(ORG_A, "billing", 3, actor="u1")

    shown = {v.version: v for v in gated.detail(ORG_A, "billing").versions}

    assert shown[1].gate is None  # was live: a rollback
    assert shown[3].gate is None  # is live
    assert shown[2].gate.passed is False and shown[2].gate.reasons[0] == admin_module.NOT_A_ROLLBACK


# ── the snapshot comes first ─────────────────────────────────────────────────


def test_a_version_whose_snapshot_cannot_be_made_is_not_made_live(reg, open_admin, caplog) -> None:
    staged(open_admin)
    caplog.set_level(logging.WARNING, logger=admin_module.logger.name)

    def down(workspace, name, version, params, tags):
        raise ConnectionError("tracking server is down")

    reg.create = down  # type: ignore[method-assign]

    message = refused(lambda: open_admin.promote(ORG_A, "billing", 2, actor="u1"), 503)

    assert "not made live" in message and "Nothing has changed" in message
    assert live(reg) == 1 and reg.alias(ORG_A, "billing", "staging") == 2  # no alias moved
    assert record_of(reg, 2) is None
    assert any("no snapshot of version 2" in r.message for r in caplog.records)


def test_a_retry_after_the_snapshot_failure_goes_through(reg, open_admin) -> None:
    staged(open_admin)
    real = reg.create
    calls = []

    def flaky(workspace, name, version, params, tags):
        calls.append(version)
        if len(calls) == 1:
            raise ConnectionError("tracking server is down")
        return real(workspace, name, version, params, tags)

    reg.create = flaky  # type: ignore[method-assign]
    refused(lambda: open_admin.promote(ORG_A, "billing", 2, actor="u1"), 503)

    open_admin.promote(ORG_A, "billing", 2, actor="u1")

    assert live(reg) == 2


# ── what the versions table can show ─────────────────────────────────────────


def test_a_version_that_would_be_gated_shows_whether_it_would_pass_when_the_gate_is_on(
    reg, gated
) -> None:
    staged(gated, versions=2)  # v1 live, v2 and v3 written
    evaluate(reg, 3)

    shown = {v.version: v for v in gated.detail(ORG_A, "billing").versions}

    assert shown[1].gate is None  # the live version
    assert shown[2].gate.passed is False and shown[2].gate.reasons == ["It has not been evaluated."]
    assert shown[3].gate.passed is True


def test_an_older_version_is_not_gated_so_it_shows_no_gate(reg, gated) -> None:
    staged(gated)
    gated.promote(
        ORG_A, "billing", 2, actor="u1", override_reason="Needed for the launch tomorrow."
    )

    shown = {v.version: v for v in gated.detail(ORG_A, "billing").versions}

    assert shown[1].gate is None and shown[2].gate is None  # v1 would be a rollback; v2 is live


def test_with_the_gate_off_no_version_shows_a_gate_but_the_detail_says_which_mode_it_is(
    reg, open_admin, gated
) -> None:
    staged(open_admin)

    off = open_admin.detail(ORG_A, "billing")

    assert off.promotion_gate == "warn" and all(v.gate is None for v in off.versions)
    assert gated.detail(ORG_A, "billing").promotion_gate == "require_eval"


def test_the_record_is_shown_on_the_version_it_was_made_for(reg, gated) -> None:
    staged(gated)
    gated.promote(
        ORG_A, "billing", 2, actor="u1", override_reason="Needed for the launch tomorrow."
    )

    shown = {v.version: v for v in gated.detail(ORG_A, "billing").versions}

    assert shown[1].promotion.outcome == "created"
    assert shown[2].promotion.outcome == "overridden" and shown[
        2
    ].promotion.override_reason.startswith("Needed")


# ── the request ──────────────────────────────────────────────────────────────


def test_the_override_reason_is_measured_after_it_is_trimmed() -> None:
    from pydantic import ValidationError

    from ai_engineer_lab.api.agent_routes import PromoteRequest

    assert PromoteRequest(version=2).override_reason is None
    assert (
        PromoteRequest(version=2, override_reason="  Needed for the launch.  ").override_reason
        == "Needed for the launch."
    )
    for bad in ("short", " " * 40, "   short   ", "x" * 301):  # spaces cannot make up the length
        with pytest.raises(ValidationError):
            PromoteRequest(version=2, override_reason=bad)
    assert PromoteRequest(version=2, override_reason="x" * 300).override_reason == "x" * 300


# ── the record ───────────────────────────────────────────────────────────────


def test_a_record_that_cannot_be_read_is_no_record() -> None:
    assert promotion_from_tag(None) is None
    assert promotion_from_tag("") is None
    assert promotion_from_tag("not json") is None
    assert promotion_from_tag('{"outcome": 5}') is None
    assert promotion_from_tag('{"v":1}') is None  # no outcome


def test_a_record_keeps_a_few_short_reasons_so_it_fits_a_tag() -> None:
    record = PromotionRecord(
        outcome="overridden",
        mode="require_eval",
        at="2026-12-15T10:00:00+00:00",
        by="u1",
        reasons=["x" * 500] * 9,
        override_reason="y" * 300,
    )

    tag = record.to_tag()
    back = promotion_from_tag(tag)

    assert len(tag) < 2000
    assert len(back.reasons) == 5 and all(len(r) == 200 for r in back.reasons)
    assert back.override_reason == "y" * 300  # the person's own words are never cut


def test_a_record_with_a_missing_or_unknown_schema_version_is_rejected() -> None:
    payload = {"outcome": "passed", "mode": "require_eval", "at": "2026-12-15T10:00:00+00:00"}
    assert promotion_from_tag(json.dumps(payload)) is None
    assert promotion_from_tag(json.dumps({"v": 2, **payload})) is None


def test_promote_enforces_override_reason_length_directly(reg, gated) -> None:
    staged(gated)

    refused(lambda: gated.promote(ORG_A, "billing", 2, actor="u1", override_reason="short"), 422)
    refused(lambda: gated.promote(ORG_A, "billing", 2, actor="u1", override_reason="x" * 301), 422)
    assert live(reg) == 1
