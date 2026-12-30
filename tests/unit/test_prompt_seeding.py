from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import pytest

from ai_engineer_lab.agents.spec import MODEL_ID_TAG, SPEC_TAG, InvalidAgentSpec
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.prompts import seeding
from ai_engineer_lab.prompts.mlflow_backend import StoredPrompt
from ai_engineer_lab.prompts.seed_backend import seed_agent_prompts, seed_templates
from ai_engineer_lab.prompts.seeding import (
    PROMOTED_TAG,
    UnknownSeedPrompt,
    collect_seeds,
    promote_names,
    seed_registry,
)

STAGE = ["agent_answer", "agent_answer_plain", "agent_answer_tool", "agent_router", "agent_step", "agent_supervisor_select"]


class Registry:
    """An in-memory registry that is the seed step's client, store and snapshot store at once."""

    def __init__(self) -> None:
        self.prompts: dict[str, dict[int, tuple[str, dict[str, str]]]] = {}
        self.aliases: dict[str, dict[str, int]] = {}
        self.prompt_tags: dict[str, dict[str, str]] = {}
        self.registrations = 0
        self.alias_writes: list[tuple[str, int]] = []

    # client
    def register_prompt(self, name, template, commit_message, tags):
        versions = self.prompts.setdefault(name, {})
        number = max(versions, default=0) + 1
        versions[number] = (template, dict(tags))
        self.registrations += 1
        return SimpleNamespace(version=str(number))

    def set_prompt_alias(self, name, alias, version):
        self.aliases.setdefault(name, {})[alias] = version
        self.alias_writes.append((name, version))

    def get_prompt(self, name):
        return SimpleNamespace(tags=dict(self.prompt_tags.get(name, {}))) if name in self.prompts else None

    def set_prompt_tag(self, name, key, value):
        self.prompt_tags.setdefault(name, {})[key] = value

    # store
    def names(self, workspace, kind="template"):
        return sorted(n for n, v in self.prompts.items() if v[max(v)][1].get("kind") == kind)

    def versions(self, name, workspace):
        return {tags.get("template.version", f"v{n}"): n for n, (_, tags) in self.prompts.get(name, {}).items()}

    def load(self, name, number, workspace):
        versions = self.prompts.get(name)
        if not versions:
            return None
        number = number if number is not None else self.aliases.get(name, {}).get("production")
        if number not in versions:
            return None
        text, tags = versions[number]
        return StoredPrompt(label=tags.get("template.version", f"v{number}"), description="", template=text, number=number, tags=dict(tags))

    def alias_version(self, name, alias, workspace):
        return self.aliases.get(name, {}).get(alias)

    # snapshot store
    def find(self, workspace, name, version):
        return None

    def create(self, workspace, name, version, params, tags):
        return f"m-{name}-{version}"

    def record(self, workspace, name, version, model_id):
        self.prompts[name][version][1][MODEL_ID_TAG] = model_id

    def production_label(self, name):
        return self.prompts[name][self.aliases[name]["production"]][1]["template.version"]


@pytest.fixture
def reg() -> Registry:
    return Registry()


@pytest.fixture
def settings():
    return get_settings().model_copy(update={"prompt_platform_workspace": "default"})


def run(reg, settings, lines=None, **kwargs):
    return seed_registry(settings, client=reg, store=reg, snapshots=reg, say=(lines.append if lines is not None else (lambda _: None)), **kwargs)


def with_new_step_version(monkeypatch, label="v3"):
    """A release that brings a newer agent_step than the seed had."""
    real = seed_agent_prompts()
    step = dict(real["agent_step"])
    step[label] = dataclasses.replace(step["v2"], version=label, template=step["v2"].template + "\n(changed)")
    monkeypatch.setattr(seeding, "seed_agent_prompts", lambda: {**real, "agent_step": step})


def every_seed_version() -> int:
    return sum(len(versions) for _, versions in collect_seeds().values())


def test_a_fresh_registry_gets_every_seed_version_with_production_on_the_newest(reg, settings) -> None:
    report = run(reg, settings)

    assert len(report.registered) == every_seed_version() and report.skipped == []
    assert sorted(report.aliases_set) == sorted(collect_seeds())
    assert reg.production_label("qa") == "v3" and reg.production_label("agent_step") == "v2" and reg.production_label("classify") == "v0"
    assert reg.prompt_tags["agent_step"][PROMOTED_TAG] == "v2"


def test_explicit_seed_template_promotion_respects_the_live_eval_gate(reg, settings, monkeypatch) -> None:
    from ai_engineer_lab.evaluation import prompt_drift

    run(reg, settings)
    reg.set_prompt_alias("qa", "production", 1)
    gated = settings.model_copy(update={"prompt_promotion_datasets": {"qa": "reviewed"}})

    def refuse(*args, **kwargs):
        raise prompt_drift.DriftError("evaluation missing")

    monkeypatch.setattr(prompt_drift, "require_passing_evaluation", refuse)
    with pytest.raises(prompt_drift.DriftError, match="evaluation missing"):
        run(reg, gated, promote=["qa"])
    assert reg.production_label("qa") == "v1"
    monkeypatch.setattr(prompt_drift, "require_passing_evaluation", lambda *args, **kwargs: None)
    run(reg, gated, promote=["qa"])
    assert reg.production_label("qa") == "v3"


def test_seeded_prompts_carry_their_kind_description_and_agents_their_spec(reg, settings) -> None:
    run(reg, settings)

    assert reg.prompts["qa"][1][1]["kind"] == "template" and reg.prompts["qa"][1][1]["template.description"]
    assert reg.prompts["agent_router"][1][1]["kind"] == "agent"
    assert SPEC_TAG in reg.prompts["general-assistant"][1][1] and reg.prompts["general-assistant"][1][1]["kind"] == "agent_definition"


def test_the_seeded_agent_gets_a_snapshot_once(reg, settings) -> None:
    first = run(reg, settings)
    second = run(reg, settings)

    assert first.snapshots == ["general-assistant"] and second.snapshots == []


def test_running_again_changes_nothing(reg, settings) -> None:
    run(reg, settings)
    registrations, writes = reg.registrations, list(reg.alias_writes)

    report = run(reg, settings, promote_on_release=STAGE)

    assert report.registered == [] and report.aliases_set == [] and report.promoted == []
    assert (reg.registrations, reg.alias_writes) == (registrations, writes)
    assert len(report.skipped) == every_seed_version()


def test_a_new_seed_version_is_registered_but_does_not_go_live_unless_the_prompt_is_listed(reg, settings, monkeypatch) -> None:
    run(reg, settings)
    with_new_step_version(monkeypatch)
    lines: list[str] = []

    report = run(reg, settings, lines)

    assert report.registered == ["agent_step:v3"] and report.promoted == []
    assert reg.production_label("agent_step") == "v2"
    assert any("the production alias was left where it was" in line for line in lines)


def test_a_listed_prompt_is_promoted_once_per_release(reg, settings, monkeypatch) -> None:
    run(reg, settings)
    with_new_step_version(monkeypatch)

    first = run(reg, settings, promote_on_release=STAGE)

    assert first.promoted == ["agent_step"] and reg.production_label("agent_step") == "v3"
    assert reg.prompt_tags["agent_step"][PROMOTED_TAG] == "v3"
    assert run(reg, settings, promote_on_release=STAGE).promoted == []


def test_a_rollback_made_after_a_release_stands_until_the_next_release(reg, settings, monkeypatch) -> None:
    run(reg, settings)
    with_new_step_version(monkeypatch)
    run(reg, settings, promote_on_release=STAGE)
    reg.aliases["agent_step"]["production"] = 2  # an operator rolls agent_step back to registry version 2 (v2)

    again = run(reg, settings, promote_on_release=STAGE)
    assert again.promoted == [] and reg.production_label("agent_step") == "v2"

    with_new_step_version(monkeypatch, "v4")
    next_release = run(reg, settings, promote_on_release=STAGE)
    assert next_release.promoted == ["agent_step"] and reg.production_label("agent_step") == "v4"


def test_a_prompt_nobody_promoted_yet_is_promoted_the_first_time_it_is_listed(reg, settings, monkeypatch) -> None:
    run(reg, settings)
    reg.prompt_tags["agent_step"].pop(PROMOTED_TAG)  # an environment from before releases were tracked
    with_new_step_version(monkeypatch)

    assert run(reg, settings, promote_on_release=["agent_step"]).promoted == ["agent_step"]


def test_a_prompt_that_is_not_listed_is_never_promoted_by_a_release(reg, settings, monkeypatch) -> None:
    run(reg, settings)
    with_new_step_version(monkeypatch)

    run(reg, settings, promote_on_release=["agent_router"])

    assert reg.production_label("agent_step") == "v2"


def test_naming_a_prompt_to_promote_moves_it_to_the_newest_seed_version_and_remembers_it(reg, settings, monkeypatch) -> None:
    run(reg, settings)
    with_new_step_version(monkeypatch)

    report = run(reg, settings, promote=["agent_step"])

    assert report.promoted == ["agent_step"] and reg.production_label("agent_step") == "v3"
    assert reg.prompt_tags["agent_step"][PROMOTED_TAG] == "v3"
    assert run(reg, settings, promote_on_release=["agent_step"]).promoted == []  # the release step sees it done


def test_a_name_that_is_not_a_seed_prompt_is_refused_before_anything_is_written(reg, settings) -> None:
    with pytest.raises(UnknownSeedPrompt, match="no seed prompt named nope"):
        run(reg, settings, promote=["nope"])

    assert reg.registrations == 0


def test_a_listed_name_that_is_not_a_seed_prompt_is_noted_and_does_not_stop_the_start(reg, settings) -> None:
    lines: list[str] = []

    run(reg, settings, lines, promote_on_release=["typo_prompt"])

    assert any("typo_prompt, which is not a seed prompt; ignored" in line for line in lines)
    assert reg.registrations == every_seed_version()


def test_a_dry_run_reports_and_writes_nothing(reg, settings, monkeypatch) -> None:
    run(reg, settings)
    with_new_step_version(monkeypatch)
    registrations, writes, tags = reg.registrations, list(reg.alias_writes), {k: dict(v) for k, v in reg.prompt_tags.items()}
    lines: list[str] = []

    report = run(reg, settings, lines, dry_run=True, promote_on_release=["agent_step"])

    assert (reg.registrations, reg.alias_writes, reg.prompt_tags) == (registrations, writes, tags)
    assert report.registered == [] and report.promoted == [] and report.snapshots == []
    assert any(line.strip() == "register  agent_step:v3" for line in lines)
    assert any("promote   agent_step@production -> v3 (dry run)" in line for line in lines)


def test_a_dry_run_on_an_empty_registry_registers_nothing(reg, settings) -> None:
    run(reg, settings, dry_run=True)

    assert reg.registrations == 0 and reg.prompts == {}


def test_a_seed_agent_with_a_spec_the_server_would_reject_stops_everything_first(reg, settings, monkeypatch) -> None:
    bad = {"description": "Uses a tool that is not there", "tools": ["rm-rf"]}
    monkeypatch.setattr(seeding, "seed_agent_definitions", lambda: {"bad-agent": {"v1": (seed_templates()["qa"]["v1"], bad)}})

    with pytest.raises(InvalidAgentSpec):
        run(reg, settings)

    assert reg.registrations == 0


def test_the_default_promote_list_is_exactly_the_prompts_the_agent_code_supplies_variables_for(settings) -> None:
    assert sorted(promote_names(settings)) == STAGE
    assert sorted(seed_agent_prompts()) == STAGE  # a new stage prompt must be added to the default, or this says so


def test_the_promote_setting_is_comma_separated_and_can_be_turned_off(settings) -> None:
    assert promote_names(settings.model_copy(update={"prompt_seed_promote": " agent_step, ,agent_router,"})) == ["agent_step", "agent_router"]
    assert promote_names(settings.model_copy(update={"prompt_seed_promote": ""})) == []
