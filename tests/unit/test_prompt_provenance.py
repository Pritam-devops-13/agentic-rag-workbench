from __future__ import annotations

import pytest

from ai_engineer_lab.prompts.provenance import (
    current_stage_versions,
    evaluation_provenance,
    metric_key,
    sample_groups,
    score_breakdown,
    stage_prompt_tags,
    stale_prompts,
    versions_from_tags,
    versions_seen,
)
from ai_engineer_lab.prompts.seed_backend import seed_agent_prompts


def test_versions_become_tags_and_back() -> None:
    versions = {"agent_step": "v2", "agent_supervisor_select": "v1"}

    tags = stage_prompt_tags(versions)

    assert tags == {"prompt.agent_step": "v2", "prompt.agent_supervisor_select": "v1"}
    assert versions_from_tags(tags) == versions


def test_nothing_is_tagged_when_nothing_is_known() -> None:
    assert stage_prompt_tags(None) == {} and stage_prompt_tags({}) == {}
    assert stage_prompt_tags({"agent_step": ""}) == {}


def test_only_stage_prompt_tags_are_read_back() -> None:
    tags = {"agent": "billing", "agent_version": "3", "prompt.agent_step": "v2", "prompt.Bad Name": "v1", "prompt.agent_router": "", "mlflow.user": "x"}

    assert versions_from_tags(tags) == {"agent_step": "v2"}
    assert versions_from_tags(None) == {}


def test_the_current_versions_are_the_live_ones_of_every_stage_prompt() -> None:
    current = current_stage_versions()

    assert set(current) == set(seed_agent_prompts())
    assert current["agent_step"] == "v2" and current["agent_router"] == "v1"


def test_a_stage_prompt_that_cannot_be_found_is_left_out_not_guessed() -> None:
    assert current_stage_versions(names=["agent_step", "no_such_prompt"]) == {"agent_step": "v2"}


def test_a_score_stands_while_the_versions_it_was_measured_under_are_still_live() -> None:
    assert stale_prompts({"agent_step": "v2"}, {"agent_step": "v2"}) == {}


def test_a_score_is_stale_where_a_stage_prompt_has_moved_on() -> None:
    recorded = {"agent_step": "v1", "agent_router": "v1"}
    current = {"agent_step": "v2", "agent_router": "v1"}

    assert stale_prompts(recorded, current) == {"agent_step": ("v1", "v2")}


def test_a_prompt_in_only_one_of_the_two_counts_as_a_difference() -> None:
    assert stale_prompts({"agent_step": "v1"}, {}) == {"agent_step": ("v1", None)}
    assert stale_prompts({}, {"agent_step": "v1"}) == {"agent_step": (None, "v1")}


def test_a_judged_trace_belongs_to_its_agent_version_and_each_stage_prompt_version() -> None:
    sample = {"sample_id": "t1", "agent": "billing", "agent_version": "3", "prompt_versions": {"agent_step": "v2", "agent_router": "v1"}}

    assert sample_groups(sample) == ["agent.billing.v3", "prompt.agent_router.v1", "prompt.agent_step.v2"]
    assert sample_groups({"sample_id": "t2"}) == []  # a trace from before versions were recorded
    assert sample_groups({"sample_id": "t3", "agent": "billing"}) == []  # no version, no group


def test_scores_are_grouped_by_version_and_unjudged_or_unversioned_samples_add_to_none() -> None:
    samples = [
        {"sample_id": "a", "agent": "billing", "agent_version": "2", "prompt_versions": {"agent_step": "v1"}},
        {"sample_id": "b", "agent": "billing", "agent_version": "2", "prompt_versions": {"agent_step": "v2"}},
        {"sample_id": "c", "prompt_versions": {"agent_step": "v2"}},
        {"sample_id": "d"},
        {"sample_id": "e", "agent": "billing", "agent_version": "2", "prompt_versions": {"agent_step": "v2"}},
    ]

    grouped = score_breakdown(samples, {"a": 0.5, "b": 0.9, "c": 0.7, "d": 1.0})  # e was not judged

    assert grouped == {"agent.billing.v2": [0.5, 0.9], "prompt.agent_step.v1": [0.5], "prompt.agent_step.v2": [0.9, 0.7]}


def test_the_versions_a_batch_ran_under_are_listed_with_every_one_when_it_spans_a_release() -> None:
    samples = [{"prompt_versions": {"agent_step": "v1"}}, {"prompt_versions": {"agent_step": "v2", "agent_router": "v1"}}, {}, {"prompt_versions": {"agent_step": "v1"}}]

    assert versions_seen(samples) == {"agent_router": "v1", "agent_step": "v1,v2"}


@pytest.mark.parametrize(
    ("group", "key"),
    [("agent.billing.v3", "mean_score.agent.billing.v3"), ("prompt.agent_step.v2", "mean_score.prompt.agent_step.v2"), ("agent.we ird=name.v1", "mean_score.agent.we ird_name.v1")],
)
def test_a_group_becomes_a_metric_name_mlflow_accepts(group, key) -> None:
    assert metric_key("mean_score", group) == key


def test_an_evaluation_records_the_live_stage_prompts_and_what_it_evaluated() -> None:
    tags = evaluation_provenance(prompt="qa:v3", agent="billing", agent_version=4, model="local-llama32")

    assert tags["prompt.agent_step"] == "v2" and tags["prompt.agent_router"] == "v1"
    assert (tags["eval.prompt"], tags["eval.agent"], tags["eval.model"]) == ("qa:v3", "billing:v4", "local-llama32")


def test_an_evaluation_of_nothing_in_particular_records_only_the_stage_prompts() -> None:
    tags = evaluation_provenance()

    assert set(tags) == {f"prompt.{name}" for name in seed_agent_prompts()}
