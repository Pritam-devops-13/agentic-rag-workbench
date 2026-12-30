from __future__ import annotations

import json

import pytest

from ai_engineer_lab.agents import admin as admin_module
from ai_engineer_lab.agents.admin import AgentAdmin, AgentAdminError, AgentDraft
from ai_engineer_lab.agents.catalog import AgentCatalog
from ai_engineer_lab.agents.spec import KIND, MODEL_ID_TAG, SPEC_TAG
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.prompts.mlflow_backend import StoredPrompt
from ai_engineer_lab.tracking.workspaces import tenant_workspace_name

PLATFORM = "default"
ORG_A, ORG_B = "org_AAA111", "org_BBB222"


class Registry:
    """An in-memory registry that is the catalog's store, the admin's writer and the snapshot store at once."""

    def __init__(self) -> None:
        self._data: dict[tuple[str | None, str], dict[int, tuple[str, dict[str, str]]]] = {}
        self._aliases: dict[tuple[str | None, str], dict[str, int]] = {}
        self.snapshots: list[tuple] = []

    @staticmethod
    def _ws(tenant_id):
        return tenant_workspace_name(tenant_id) if tenant_id else None

    def seed(self, workspace, name, text, spec: dict | str | None, *, kind=KIND, production=True) -> int:
        tags = {"kind": kind}
        if spec is not None:
            tags[SPEC_TAG] = spec if isinstance(spec, str) else json.dumps(spec)
        versions = self._data.setdefault((workspace, name), {})
        number = max(versions, default=0) + 1
        versions[number] = (text, tags)
        if production:
            self._aliases.setdefault((workspace, name), {})["production"] = number
        return number

    # ── AgentWriter (by organization)
    def prompt_kind(self, tenant_id, name):
        versions = self._data.get((self._ws(tenant_id), name))
        return versions[max(versions)][1].get("kind", "") if versions else None

    def agent_names(self, tenant_id):
        ws = self._ws(tenant_id)
        return sorted(n for (w, n), v in self._data.items() if w == ws and v[max(v)][1].get("kind") == KIND)

    def version_numbers(self, tenant_id, name):
        return sorted(self._data.get((self._ws(tenant_id), name), {}))

    def version_tags(self, tenant_id, name):
        return {n: dict(tags) for n, (_, tags) in self._data.get((self._ws(tenant_id), name), {}).items()}

    def set_version_tag(self, tenant_id, name, version, key, value):
        self._data[(self._ws(tenant_id), name)][version][1][key] = value

    def register(self, tenant_id, name, instructions, spec_json):
        return self.seed(self._ws(tenant_id), name, instructions, spec_json, production=False)

    def alias(self, tenant_id, name, alias):
        return self._aliases.get((self._ws(tenant_id), name), {}).get(alias)

    def set_alias(self, tenant_id, name, alias, version):
        self._aliases.setdefault((self._ws(tenant_id), name), {})[alias] = version

    # ── PromptStore (by workspace)
    def names(self, workspace, kind="template"):
        return sorted(n for (w, n), v in self._data.items() if w == workspace and v[max(v)][1].get("kind") == kind)

    def versions(self, name, workspace):
        raise AssertionError("not used")

    def load(self, name, number, workspace):
        versions = self._data.get((workspace, name))
        if not versions:
            return None
        if number is None:
            number = self._aliases.get((workspace, name), {}).get("production")
        if number not in versions:
            return None
        text, tags = versions[number]
        created = getattr(self, "created_at", {}).get((workspace, name))
        return StoredPrompt(
            label=f"v{number}", description="", template=text, number=number, tags=dict(tags), created_at=created
        )

    def alias_version(self, name, alias, workspace):
        return self._aliases.get((workspace, name), {}).get(alias)

    def delete_agent(self, tenant_id, name):
        ws = self._ws(tenant_id)
        count = len(self._data.pop((ws, name), {}))
        self._aliases.pop((ws, name), None)
        return count

    # ── SnapshotStore
    def find(self, workspace, name, version):
        return None

    def create(self, workspace, name, version, params, tags):
        self.snapshots.append((workspace, name, version, params, tags))
        return f"m-{name}-{version}"

    def record(self, workspace, name, version, model_id):
        self._data[(workspace, name)][version][1][MODEL_ID_TAG] = model_id


@pytest.fixture
def reg() -> Registry:
    return Registry()


@pytest.fixture
def admin(reg) -> AgentAdmin:
    settings = get_settings().model_copy(update={"prompt_platform_workspace": PLATFORM, "prompt_cache_ttl_seconds": 30.0})
    catalog = AgentCatalog(settings, store=reg)
    return AgentAdmin(settings, catalog, reg, reg, git_sha="abc1234")


def draft(**fields) -> AgentDraft:
    base = {"description": "Answers questions about billing", "instructions": "You handle billing."}
    return AgentDraft(**{**base, **fields})


def refused(call, status: int) -> str:
    with pytest.raises(AgentAdminError) as caught:
        call()
    assert caught.value.status == status
    return caught.value.message


def test_a_new_agent_goes_live_with_a_snapshot(admin, reg) -> None:
    detail = admin.create(ORG_A, "billing", draft(tools=["calculator"]))

    assert (detail.name, detail.version, detail.source, detail.editable) == ("billing", 1, "organization", True)
    assert [(v.version, v.production, v.staging) for v in detail.versions] == [(1, True, False)]
    assert detail.model_id == "m-billing-1" and detail.instructions == "You handle billing."
    workspace, name, version, params, tags = reg.snapshots[0]
    assert (workspace, name, version) == (tenant_workspace_name(ORG_A), "billing", 1)
    assert params["tools"] == "calculator" and tags["git_sha"] == "abc1234"


def test_a_created_agent_is_visible_at_once_and_only_to_its_organization(admin) -> None:
    admin.list(ORG_A)  # warm the cache with the old, empty list
    admin.create(ORG_A, "billing", draft())

    assert [a.name for a in admin.list(ORG_A)] == ["billing"]
    assert admin.list(ORG_B) == []
    refused(lambda: admin.detail(ORG_B, "billing"), 404)


@pytest.mark.parametrize("name", ["agent", "auto", "options"])
def test_the_names_chat_agent_already_means_are_reserved(admin, name) -> None:
    assert "reserved" in refused(lambda: admin.create(ORG_A, name, draft()), 422)


def test_an_existing_name_is_a_conflict(admin) -> None:
    admin.create(ORG_A, "billing", draft())

    assert "already exists" in refused(lambda: admin.create(ORG_A, "billing", draft()), 409)


def test_a_self_hand_off_is_refused(admin) -> None:
    message = refused(lambda: admin.create(ORG_A, "billing", draft(handoffs=["billing"], handoff_mode="fixed")), 422)

    assert "cannot hand off to itself" in message


def test_at_most_a_fixed_number_of_agents_per_organization(admin, monkeypatch) -> None:
    monkeypatch.setattr(admin_module, "MAX_AGENTS_PER_ORGANIZATION", 2)
    admin.create(ORG_A, "one-agent", draft())
    admin.create(ORG_A, "two-agent", draft())

    assert "at most 2" in refused(lambda: admin.create(ORG_A, "three-agent", draft()), 409)
    admin.create(ORG_B, "three-agent", draft())  # another organization has its own allowance


def test_a_hand_off_to_an_agent_that_does_not_exist_yet_is_saved_with_a_warning(admin) -> None:
    detail = admin.create(ORG_A, "front", draft(handoffs=["billing"], handoff_mode="model"))

    assert detail.warnings == ["hand-off target 'billing' is not an agent yet; it is skipped until it exists"]


def test_a_max_tokens_the_run_budget_can_never_afford_is_saved_with_a_warning(admin) -> None:
    admin._settings = admin._settings.model_copy(update={"agent_run_token_budget": 2000})

    over = admin.create(ORG_A, "wordy", draft(max_tokens=2000))
    under = admin.create(ORG_A, "terse", draft(max_tokens=1999))
    unset = admin.create(ORG_A, "plain", draft())

    assert len(over.warnings) == 1 and "2000" in over.warnings[0] and "AGENT_RUN_TOKEN_BUDGET" in over.warnings[0]
    assert under.warnings == [] and unset.warnings == []  # nothing to say about an agent that can be afforded, or sets none


def test_an_organization_can_replace_a_platform_agent_for_itself_only(admin, reg) -> None:
    reg.seed(PLATFORM, "support", "platform text", {"description": "Platform support agent"})

    before = admin.detail(ORG_A, "support")
    assert (before.source, before.editable, before.versions) == ("platform", False, [])

    admin.create(ORG_A, "support", draft(instructions="our text"))

    assert admin.detail(ORG_A, "support").instructions == "our text"
    assert admin.detail(ORG_B, "support").instructions == "platform text"


def test_a_new_version_waits_on_staging_until_it_is_promoted(admin, reg) -> None:
    admin.create(ORG_A, "billing", draft(instructions="v1 text"))

    detail = admin.add_version(ORG_A, "billing", draft(instructions="v2 text"))

    assert detail.instructions == "v1 text" and detail.version == 1  # still what runs
    assert [(v.version, v.production, v.staging) for v in detail.versions] == [(1, True, False), (2, False, True)]
    assert len(reg.snapshots) == 1  # no snapshot until it is promoted


def test_the_list_names_the_version_waiting_on_staging_only_when_asked(admin, reg) -> None:
    reg.seed(PLATFORM, "support", "platform text", {"description": "Platform support agent"})
    admin.create(ORG_A, "billing", draft(instructions="v1 text"))
    admin.add_version(ORG_A, "billing", draft(instructions="v2 text"))
    admin.create(ORG_A, "plain", draft(instructions="only live"))

    plain = {a.name: a.staging_version for a in admin.list(ORG_A)}
    asked = {a.name: a.staging_version for a in admin.list(ORG_A, with_staging=True)}

    assert plain == {"billing": None, "plain": None, "support": None}
    assert asked == {"billing": 2, "plain": None, "support": None}  # a platform agent's registry is not ours to read


def test_the_lists_staging_version_is_the_one_the_detail_marks_as_staging(admin) -> None:
    admin.create(ORG_A, "billing", draft(instructions="v1 text"))
    admin.add_version(ORG_A, "billing", draft(instructions="v2 text"))
    admin.promote(ORG_A, "billing", 2)

    [billing] = [a for a in admin.list(ORG_A, with_staging=True) if a.name == "billing"]

    marked = [v.version for v in admin.detail(ORG_A, "billing").versions if v.staging]
    assert [billing.staging_version] == (marked or [None])


def test_a_summary_says_when_the_running_version_was_written_in_utc(admin, reg) -> None:
    from datetime import UTC, datetime

    reg.seed(PLATFORM, "support", "platform text", {"description": "Platform support agent"})
    reg.created_at = {(PLATFORM, "support"): 1_700_000_000_000}

    [support] = [a for a in admin.list(ORG_A) if a.name == "support"]

    assert support.updated_at == datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)
    assert admin.detail(ORG_A, "support").updated_at == support.updated_at


def test_a_summary_without_a_timestamp_has_none(admin) -> None:
    admin.create(ORG_A, "billing", draft(instructions="v1 text"))

    assert admin.detail(ORG_A, "billing").updated_at is None


def test_promoting_moves_production_and_records_that_versions_snapshot(admin, reg) -> None:
    admin.create(ORG_A, "billing", draft(instructions="v1 text"))
    admin.add_version(ORG_A, "billing", draft(instructions="v2 text"))

    detail = admin.promote(ORG_A, "billing", 2)

    assert (detail.version, detail.instructions, detail.model_id) == (2, "v2 text", "m-billing-2")
    assert [s[2] for s in reg.snapshots] == [1, 2]


def test_rolling_back_is_promoting_an_older_version_and_reuses_its_snapshot(admin, reg) -> None:
    admin.create(ORG_A, "billing", draft(instructions="v1 text"))
    admin.add_version(ORG_A, "billing", draft(instructions="v2 text"))
    admin.promote(ORG_A, "billing", 2)

    detail = admin.promote(ORG_A, "billing", 1)

    assert (detail.version, detail.instructions, detail.model_id) == (1, "v1 text", "m-billing-1")
    assert [s[2] for s in reg.snapshots] == [1, 2]


def test_a_version_that_does_not_exist_cannot_be_promoted(admin) -> None:
    admin.create(ORG_A, "billing", draft())

    assert "no version 9" in refused(lambda: admin.promote(ORG_A, "billing", 9), 404)


def test_a_version_whose_spec_is_broken_cannot_be_promoted(admin, reg) -> None:
    admin.create(ORG_A, "billing", draft())
    reg.seed(tenant_workspace_name(ORG_A), "billing", "bad", {"description": "Uses a tool that is not there", "tools": ["x"]}, production=False)

    assert "cannot be promoted" in refused(lambda: admin.promote(ORG_A, "billing", 2), 409)
    assert admin.detail(ORG_A, "billing").version == 1


def test_versions_and_promotions_need_an_agent_of_the_organizations_own(admin, reg) -> None:
    reg.seed(PLATFORM, "support", "platform text", {"description": "Platform support agent"})
    reg.seed(tenant_workspace_name(ORG_A), "qa", "a template", None, kind="template")

    refused(lambda: admin.add_version(ORG_A, "support", draft()), 404)
    refused(lambda: admin.promote(ORG_A, "support", 1), 404)
    assert "is not an agent" in refused(lambda: admin.add_version(ORG_A, "qa", draft()), 409)
    assert "already exists" in refused(lambda: admin.create(ORG_A, "qa", draft()), 409)


def test_an_unknown_agent_has_no_detail(admin) -> None:
    refused(lambda: admin.detail(ORG_A, "nope-agent"), 404)


def test_the_draft_rejects_what_the_spec_rejects_and_too_long_instructions() -> None:
    with pytest.raises(ValueError):
        draft(tools=["rm"])
    with pytest.raises(ValueError):
        draft(instructions="x" * 8001)
    with pytest.raises(ValueError):
        draft(instructions="")


def test_deleting_an_agent_erases_every_version_and_it_is_gone_at_once(admin, reg) -> None:
    admin.create(ORG_A, "billing", draft())
    admin.add_version(ORG_A, "billing", draft(instructions="v2"))
    admin.list(ORG_A)  # warm the cache with the agent in it

    result = admin.delete(ORG_A, "billing")

    assert (result.name, result.versions_deleted, result.platform_agent_now_used) == ("billing", 2, False)
    assert admin.list(ORG_A) == []
    refused(lambda: admin.detail(ORG_A, "billing"), 404)
    assert reg.prompt_kind(ORG_A, "billing") is None


def test_a_deleted_agent_name_can_be_created_again(admin) -> None:
    admin.create(ORG_A, "billing", draft(instructions="first"))
    admin.delete(ORG_A, "billing")

    assert admin.create(ORG_A, "billing", draft(instructions="second")).version == 1


def test_only_the_organizations_own_agents_can_be_deleted(admin, reg) -> None:
    reg.seed(PLATFORM, "support", "platform text", {"description": "Platform support agent"})
    reg.seed(tenant_workspace_name(ORG_A), "qa", "a template", None, kind="template")
    admin.create(ORG_B, "billing", draft())

    refused(lambda: admin.delete(ORG_A, "support"), 404)  # the platform's: nobody deletes it here
    refused(lambda: admin.delete(ORG_A, "qa"), 404)  # not an agent
    refused(lambda: admin.delete(ORG_A, "billing"), 404)  # another organization's
    assert admin.detail(ORG_B, "billing").version == 1


def test_deleting_an_override_brings_the_platform_agent_back(admin, reg) -> None:
    reg.seed(PLATFORM, "support", "platform text", {"description": "Platform support agent"})
    admin.create(ORG_A, "support", draft(instructions="our text"))

    result = admin.delete(ORG_A, "support")

    assert result.platform_agent_now_used is True
    assert admin.detail(ORG_A, "support").instructions == "platform text"


def test_deleting_reports_the_agents_that_still_hand_off_to_it(admin) -> None:
    admin.create(ORG_A, "billing", draft())
    admin.create(ORG_A, "front", draft(handoffs=["billing"], handoff_mode="model"))
    admin.create(ORG_A, "other", draft())

    assert admin.delete(ORG_A, "billing").referenced_by == ["front"]
    assert admin.delete(ORG_A, "other").referenced_by == []


def test_a_version_shows_its_latest_evaluation_and_when_it_is_out_of_date(admin, reg, monkeypatch) -> None:
    from ai_engineer_lab.agents import evaluation as ev

    admin.create(ORG_A, "billing", draft())
    admin.add_version(ORG_A, "billing", draft(instructions="You handle billing, politely."))  # v2 on staging
    row = {"question": "q", "version": 2, "answer": "a", "tokens": 10, "steps": 3, "failed": False, "error": "",
           "score": 0.9, "label": "pass", "rationale": ""}
    summary = ev.build_summary(
        agent="billing", version=2, baseline_version=1, candidate_rows=[row] * 5, baseline_rows=[{**row, "score": 0.6}] * 5,
        planned=5, provenance={"prompt.agent_step": "v2"}, run_id="run-1", job_id="job-1",
    )
    reg.set_version_tag(ORG_A, "billing", 2, ev.SUMMARY_TAG, ev.to_tag(summary))
    monkeypatch.setattr(admin_module, "current_stage_versions", lambda tenant: {"agent_step": "v2"})

    by_version = {v.version: v for v in admin.detail(ORG_A, "billing").versions}
    assert by_version[1].evaluation is None
    shown = by_version[2].evaluation
    assert shown.candidate.mean_score == 0.9 and shown.baseline.mean_score == 0.6 and shown.delta == 0.3
    assert shown.out_of_date == [] and shown.run_id == "run-1"

    # A release moves a stage prompt, and the promotion of v2 itself makes the comparison one between other versions.
    monkeypatch.setattr(admin_module, "current_stage_versions", lambda tenant: {"agent_step": "v3"})
    admin.promote(ORG_A, "billing", 2)
    later = {v.version: v for v in admin.detail(ORG_A, "billing").versions}[2].evaluation
    assert any("agent_step was v2" in line and "v3 now" in line for line in later.out_of_date)
    assert any("Version 2 is live now" in line for line in later.out_of_date)


def test_the_generation_settings_round_trip_through_create_and_a_new_version(admin, reg) -> None:
    created = admin.create(ORG_A, "billing", draft(max_tokens=512, top_p=0.9, temperature=0.2))

    assert (created.max_tokens, created.top_p, created.temperature) == (512, 0.9, 0.2)
    stored = json.loads(reg.version_tags(ORG_A, "billing")[1][SPEC_TAG])
    assert (stored["max_tokens"], stored["top_p"], stored["temperature"]) == (512, 0.9, 0.2)
    params = reg.snapshots[0][3]
    assert (params["max_tokens"], params["top_p"], params["temperature"]) == ("512", "0.9", "0.2")

    changed = admin.add_version(ORG_A, "billing", draft(max_tokens=1024, temperature=0))

    # A change is a new version: it waits on staging while production still runs version 1.
    assert [(v.version, v.staging) for v in changed.versions] == [(1, False), (2, True)]
    assert (changed.max_tokens, changed.top_p, changed.temperature) == (512, 0.9, 0.2)
    admin.promote(ORG_A, "billing", 2)
    live = admin.detail(ORG_A, "billing")
    assert (live.max_tokens, live.top_p, live.temperature) == (1024, None, 0)


def test_an_agent_without_the_settings_stores_none_of_them_and_keeps_its_hash(admin, reg) -> None:
    from ai_engineer_lab.agents.versioning import snapshot_params

    admin.create(ORG_A, "billing", draft())

    stored = json.loads(reg.version_tags(ORG_A, "billing")[1][SPEC_TAG])
    assert not {"max_tokens", "top_p", "temperature"} & set(stored)
    assert not {"max_tokens", "top_p", "temperature"} & set(reg.snapshots[0][3])
    definition = admin._catalog.get("billing", ORG_A)
    assert "max_tokens" not in snapshot_params(definition)


def test_a_new_version_may_change_the_settings_but_not_the_workspace(admin) -> None:
    admin.create(ORG_A, "billing", draft(project_id="p1"))

    ok = admin.add_version(ORG_A, "billing", draft(temperature=1.0))
    assert [v.version for v in ok.versions] == [1, 2]
    assert refused(lambda: admin.add_version(ORG_A, "billing", draft(project_id="p2", temperature=1.0)), 409)


def test_create_records_promotion_and_returns_warning_if_snapshot_fails(admin, reg) -> None:
    def down(workspace, name, version, params, tags):
        raise ConnectionError("tracking down")

    reg.create = down  # type: ignore[method-assign]

    detail = admin.create(ORG_A, "billing", draft(), actor="u1")

    assert detail.version == 1 and detail.model_id is None
    assert detail.versions[0].promotion is not None and detail.versions[0].promotion.outcome == "created"
    assert any("tracking snapshot could not be recorded" in w for w in detail.warnings)


def test_promoting_the_live_version_is_a_noop_when_snapshotted_and_backfills_when_missing(admin, reg) -> None:
    admin.create(ORG_A, "billing", draft(), actor="u1")
    alias_calls = 0
    real_set_alias = reg.set_alias

    def count_alias(*args):
        nonlocal alias_calls
        alias_calls += 1
        return real_set_alias(*args)

    reg.set_alias = count_alias  # type: ignore[method-assign]
    assert admin.promote(ORG_A, "billing", 1, actor="u2").model_id == "m-billing-1"
    assert alias_calls == 0

    reg._data[(reg._ws(ORG_A), "billing")][1][1].pop(MODEL_ID_TAG)
    admin._catalog.invalidate(ORG_A)
    backfilled = admin.promote(ORG_A, "billing", 1, actor="u2")
    assert backfilled.model_id == "m-billing-1" and alias_calls == 0


def test_list_with_staging_matches_editable_when_tenant_is_none(admin) -> None:
    admin.create(None, "billing", draft(instructions="v1 text"))
    admin.add_version(None, "billing", draft(instructions="v2 text"))

    [billing] = admin.list(None, with_staging=True)
    assert billing.staging_version == 2
    assert admin.detail(None, "billing").editable is True


def test_stage_versions_can_be_injected_without_monkeypatching(reg) -> None:
    from ai_engineer_lab.agents import evaluation as ev

    settings = get_settings().model_copy(update={"prompt_platform_workspace": PLATFORM, "prompt_cache_ttl_seconds": 30.0})
    injected = AgentAdmin(
        settings,
        AgentCatalog(settings, store=reg),
        reg,
        reg,
        stage_versions=lambda _tenant: {"agent_step": "v9"},
    )
    injected.create(ORG_A, "billing", draft())
    injected.add_version(ORG_A, "billing", draft(instructions="v2 text"))
    r = {"question": "q", "version": 2, "answer": "a", "tokens": 10, "steps": 3, "failed": False, "error": "", "score": 0.9, "label": "pass", "rationale": ""}
    summary = ev.build_summary(
        agent="billing", version=2, baseline_version=1, candidate_rows=[r] * 5, baseline_rows=[r] * 5,
        planned=5, provenance={"prompt.agent_step": "v2"}, run_id="r1", job_id="j1",
    )
    reg.set_version_tag(ORG_A, "billing", 2, ev.SUMMARY_TAG, ev.to_tag(summary))

    v2 = {v.version: v for v in injected.detail(ORG_A, "billing").versions}[2]
    assert v2.evaluation is not None and any("v9 now" in note for note in v2.evaluation.out_of_date)

