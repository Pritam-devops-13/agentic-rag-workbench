from __future__ import annotations

from datetime import UTC, datetime

import pytest

from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.prompts import admin as admin_module
from ai_engineer_lab.prompts.admin import (
    PromptAdmin,
    PromptAdminError,
    PromptDraft,
    PromptPreviewRequest,
)
from ai_engineer_lab.prompts.mlflow_backend import StoredPrompt
from ai_engineer_lab.tracking.workspaces import tenant_workspace_name

PLATFORM = "default"
ORG_A, ORG_B = "org_AAA111", "org_BBB222"


class Registry:
    """An in-memory registry that is the admin's store and its writer at once."""

    def __init__(self) -> None:
        self._data: dict[tuple[str | None, str], dict[int, tuple[str, dict[str, str]]]] = {}
        self._aliases: dict[tuple[str | None, str], dict[str, int]] = {}
        self.invalidated: list[str | None] = []
        self.created_at: dict[tuple[str | None, str], int] = {}

    @staticmethod
    def _ws(tenant_id):
        return tenant_workspace_name(tenant_id) if tenant_id else None

    def seed(self, workspace, name, text, description="", *, kind="template", production=True) -> int:
        tags = {"kind": kind, **({"template.description": description} if description else {})}
        versions = self._data.setdefault((workspace, name), {})
        number = max(versions, default=0) + 1
        versions[number] = (text, tags)
        if production:
            self._aliases.setdefault((workspace, name), {})["production"] = number
        return number

    # ── PromptWriter (by organization)
    def prompt_kind(self, tenant_id, name):
        versions = self._data.get((self._ws(tenant_id), name))
        return versions[max(versions)][1].get("kind", "") if versions else None

    def template_names(self, tenant_id):
        ws = self._ws(tenant_id)
        return sorted(n for (w, n), v in self._data.items() if w == ws and v[max(v)][1].get("kind") == "template")

    def version_numbers(self, tenant_id, name):
        return sorted(self._data.get((self._ws(tenant_id), name), {}))

    def register(self, tenant_id, name, template, description):
        return self.seed(self._ws(tenant_id), name, template, description, production=False)

    def set_alias(self, tenant_id, name, alias, version):
        self._aliases.setdefault((self._ws(tenant_id), name), {})[alias] = version

    def delete_template(self, tenant_id, name):
        ws = self._ws(tenant_id)
        count = len(self._data.pop((ws, name), {}))
        self._aliases.pop((ws, name), None)
        return count

    # ── PromptStore (by workspace)
    def names(self, workspace, kind="template"):
        return sorted(n for (w, n), v in self._data.items() if w == workspace and v[max(v)][1].get("kind") == kind)

    def versions(self, name, workspace):
        return {f"v{n}": n for n in self._data.get((workspace, name), {})}

    def load(self, name, number, workspace):
        versions = self._data.get((workspace, name))
        if not versions:
            return None
        if number is None:
            number = self._aliases.get((workspace, name), {}).get("production")
        if number not in versions:
            return None
        text, tags = versions[number]
        return StoredPrompt(
            label=f"v{number}", description=tags.get("template.description", ""), template=text, number=number, tags=dict(tags),
            created_at=self.created_at.get((workspace, name)),
        )

    def alias_version(self, name, alias, workspace):
        return self._aliases.get((workspace, name), {}).get(alias)


@pytest.fixture
def reg() -> Registry:
    return Registry()


@pytest.fixture
def admin(reg) -> PromptAdmin:
    settings = get_settings().model_copy(update={"prompt_platform_workspace": PLATFORM})
    return PromptAdmin(settings, reg, reg, reg.invalidated.append)


def draft(template="Summarize {{ text }} in {{ style }} style.", description="Summaries") -> PromptDraft:
    return PromptDraft(template=template, description=description)


def refused(call, status: int) -> str:
    with pytest.raises(PromptAdminError) as caught:
        call()
    assert caught.value.status == status
    return caught.value.message


def test_a_new_template_goes_live_with_its_variables(admin) -> None:
    detail = admin.create(ORG_A, "summary", draft())

    assert (detail.name, detail.version, detail.label, detail.source, detail.editable) == ("summary", 1, "v1", "organization", True)
    assert detail.variables == ["style", "text"] and detail.description == "Summaries"
    assert [(v.version, v.production, v.staging) for v in detail.versions] == [(1, True, False)]
    assert detail.versions[0].template == "Summarize {{ text }} in {{ style }} style."


def test_configured_promotion_gate_uses_the_templates_own_workspace(reg, monkeypatch) -> None:
    from ai_engineer_lab.evaluation import prompt_drift

    settings = get_settings().model_copy(update={"prompt_promotion_datasets": {"qa": "reviewed"}})
    admin = PromptAdmin(settings, reg, reg, reg.invalidated.append)
    for org in (ORG_A, ORG_B):
        admin.create(org, "qa", draft("Live {{ question }}"))
        admin.add_version(org, "qa", draft("Candidate {{ question }}"))

    def gate(config, *, workspace, name, version, store, dataset_name=None, expected_dataset_id=None, model=None, baseline_workspace=None):
        assert name == "qa" and version == 2 and store is reg
        assert dataset_name == "reviewed"
        assert baseline_workspace == settings.prompt_platform_workspace
        if workspace != tenant_workspace_name(ORG_A):
            raise prompt_drift.DriftError("evaluation missing in this workspace")

    monkeypatch.setattr(prompt_drift, "require_passing_evaluation", gate)
    assert "workspace" in refused(lambda: admin.promote(ORG_B, "qa", 2), 409)
    assert admin.detail(ORG_B, "qa").version == 1
    assert admin.promote(ORG_A, "qa", 2).version == 2


def test_the_text_and_description_are_trimmed_and_the_text_cannot_be_blank() -> None:
    assert draft("  hello {{ x }}\n", "  d ").template == "hello {{ x }}" and draft("x", "  d ").description == "d"
    with pytest.raises(ValueError):
        draft("   \n")


def test_a_created_template_is_visible_at_once_and_only_to_its_organization(admin, reg) -> None:
    admin.list(ORG_A)
    admin.create(ORG_A, "summary", draft())

    assert [t.name for t in admin.list(ORG_A)] == ["summary"]
    assert admin.list(ORG_B) == []
    refused(lambda: admin.detail(ORG_B, "summary"), 404)
    assert reg.invalidated == [ORG_A]  # the cache of the organization that changed, no other


@pytest.mark.parametrize("name", ["options", "agent_step", "agent_anything"])
def test_names_the_platform_uses_are_reserved(admin, name) -> None:
    assert "reserved" in refused(lambda: admin.create(ORG_A, name, draft()), 422)


def test_a_template_that_cannot_be_parsed_is_refused_with_the_line(admin) -> None:
    message = refused(lambda: admin.create(ORG_A, "broken", draft("line one\n{% if %}\nline three")), 422)

    assert message.startswith("Template syntax error on line 2")


def test_a_template_the_sandbox_refuses_is_never_saved(admin, reg) -> None:
    refused(lambda: admin.create(ORG_A, "hostile", draft("{{ ''.__class__.__mro__ }}")), 422)

    assert reg.prompt_kind(ORG_A, "hostile") is None


def test_a_template_that_only_fails_on_empty_values_is_still_saved(admin) -> None:
    assert admin.create(ORG_A, "maths", draft("{{ 1 / n }}")).version == 1


def test_an_existing_name_is_a_conflict(admin) -> None:
    admin.create(ORG_A, "summary", draft())

    assert "already exists" in refused(lambda: admin.create(ORG_A, "summary", draft()), 409)


def test_at_most_a_fixed_number_of_templates_per_organization(admin, monkeypatch) -> None:
    monkeypatch.setattr(admin_module, "MAX_TEMPLATES_PER_ORGANIZATION", 2)
    admin.create(ORG_A, "one-t", draft())
    admin.create(ORG_A, "two-t", draft())

    assert "at most 2" in refused(lambda: admin.create(ORG_A, "three-t", draft()), 409)
    admin.create(ORG_B, "three-t", draft())


def test_a_name_an_agent_already_uses_cannot_become_a_template(admin, reg) -> None:
    reg.seed(tenant_workspace_name(ORG_A), "billing", "You handle billing.", kind="agent_definition")

    assert "already exists" in refused(lambda: admin.create(ORG_A, "billing", draft()), 409)
    refused(lambda: admin.add_version(ORG_A, "billing", draft()), 409)


def test_an_organization_can_replace_a_platform_template_for_itself_only(admin, reg) -> None:
    reg.seed(PLATFORM, "qa", "Answer: {{ question }}", "Plain Q&A")

    before = admin.detail(ORG_A, "qa")
    assert (before.source, before.editable, before.template) == ("platform", False, "Answer: {{ question }}")

    admin.create(ORG_A, "qa", draft("Our answer: {{ question }}"))

    assert admin.detail(ORG_A, "qa").template == "Our answer: {{ question }}"
    assert admin.detail(ORG_B, "qa").template == "Answer: {{ question }}"
    assert {t.name: t.source for t in admin.list(ORG_A)} == {"qa": "organization"}


def test_a_new_version_waits_on_staging_until_it_is_promoted(admin) -> None:
    admin.create(ORG_A, "summary", draft("v1 {{ text }}"))

    detail = admin.add_version(ORG_A, "summary", draft("v2 {{ text }}"))

    assert detail.template == "v1 {{ text }}" and detail.version == 1  # still what runs
    assert [(v.version, v.production, v.staging) for v in detail.versions] == [(1, True, False), (2, False, True)]
    assert detail.versions[1].template == "v2 {{ text }}"


def test_promoting_moves_production_and_rolling_back_is_promoting_an_older_version(admin) -> None:
    admin.create(ORG_A, "summary", draft("v1 {{ text }}"))
    admin.add_version(ORG_A, "summary", draft("v2 {{ text }}"))

    assert admin.promote(ORG_A, "summary", 2).template == "v2 {{ text }}"
    assert admin.promote(ORG_A, "summary", 1).template == "v1 {{ text }}"


def test_a_missing_version_or_template_cannot_be_promoted_or_extended(admin) -> None:
    admin.create(ORG_A, "summary", draft())

    assert "no version 9" in refused(lambda: admin.promote(ORG_A, "summary", 9), 404)
    refused(lambda: admin.promote(ORG_A, "nothing", 1), 404)
    refused(lambda: admin.add_version(ORG_A, "nothing", draft()), 404)


def test_a_platform_template_is_not_changed_here(admin, reg) -> None:
    reg.seed(PLATFORM, "qa", "Answer: {{ question }}")

    refused(lambda: admin.add_version(ORG_A, "qa", draft()), 404)
    refused(lambda: admin.promote(ORG_A, "qa", 1), 404)
    refused(lambda: admin.delete(ORG_A, "qa"), 404)


def test_deleting_erases_every_version_and_it_is_gone_at_once(admin, reg) -> None:
    admin.create(ORG_A, "summary", draft())
    admin.add_version(ORG_A, "summary", draft("v2 {{ text }}"))

    result = admin.delete(ORG_A, "summary")

    assert (result.name, result.versions_deleted, result.platform_template_now_used) == ("summary", 2, False)
    assert admin.list(ORG_A) == []
    assert admin.create(ORG_A, "summary", draft()).version == 1  # the name is free again


def test_deleting_an_override_brings_the_platform_template_back(admin, reg) -> None:
    reg.seed(PLATFORM, "qa", "Answer: {{ question }}")
    admin.create(ORG_A, "qa", draft("Ours {{ question }}"))

    assert admin.delete(ORG_A, "qa").platform_template_now_used is True
    assert admin.detail(ORG_A, "qa").template == "Answer: {{ question }}"


def test_only_templates_are_deleted_here(admin, reg) -> None:
    reg.seed(tenant_workspace_name(ORG_A), "billing", "x", kind="agent_definition")

    refused(lambda: admin.delete(ORG_A, "billing"), 404)


def test_a_preview_fills_the_live_version_in_without_a_model(admin) -> None:
    admin.create(ORG_A, "summary", draft("Summarize {{ text }} in {{ style }} style."))

    preview = admin.preview(ORG_A, "summary", PromptPreviewRequest(variables={"text": "Alice met Bob.", "style": "one sentence"}))

    assert preview.rendered_prompt == "Summarize Alice met Bob. in one sentence style."
    assert preview.variables == ["style", "text"] and preview.missing == []


def test_a_preview_can_render_any_version_and_names_the_variables_left_empty(admin) -> None:
    admin.create(ORG_A, "summary", draft("v1 {{ text }}"))
    admin.add_version(ORG_A, "summary", draft("v2 {{ text }} {{ style }}"))

    preview = admin.preview(ORG_A, "summary", PromptPreviewRequest(variables={"text": "x", "style": "  "}, version=2))

    assert preview.rendered_prompt == "v2 x   " and preview.missing == ["style"]
    refused(lambda: admin.preview(ORG_A, "summary", PromptPreviewRequest(version=7)), 404)
    refused(lambda: admin.preview(ORG_A, "nothing", PromptPreviewRequest()), 404)


def test_a_template_that_fails_on_the_values_given_is_a_422_not_a_crash(admin) -> None:
    admin.create(ORG_A, "maths", draft("{{ 1 / n }}"))

    assert "cannot be rendered with these values" in refused(lambda: admin.preview(ORG_A, "maths", PromptPreviewRequest(variables={"n": "x"})), 422)


def test_the_preview_values_are_bounded() -> None:
    with pytest.raises(ValueError):
        PromptPreviewRequest(variables={f"v{i}": "x" for i in range(21)})
    with pytest.raises(ValueError):
        PromptPreviewRequest(variables={"v": "x" * 8001})


def test_the_options_state_the_limits(admin) -> None:
    assert admin.options().limits.model_dump() == {"template_chars": 20000, "description_chars": 200, "templates_per_organization": 100}


def test_the_summary_and_detail_carry_when_the_live_version_was_created(admin, reg) -> None:
    reg.seed(PLATFORM, "qa", "Answer {{ question }}", "Plain Q&A")
    reg.created_at[(PLATFORM, "qa")] = 1_780_000_000_000

    [listed] = admin.list(ORG_A)
    detail = admin.detail(ORG_A, "qa")

    expected = datetime.fromtimestamp(1_780_000_000, tz=UTC)
    assert listed.updated_at == expected and detail.updated_at == expected
    assert expected.tzinfo is not None


def test_a_template_whose_registry_gave_no_time_has_no_updated_at(admin, reg) -> None:
    reg.seed(PLATFORM, "qa", "Answer {{ question }}", "Plain Q&A")

    [listed] = admin.list(ORG_A)

    assert listed.updated_at is None
    assert admin.detail(ORG_A, "qa").updated_at is None
