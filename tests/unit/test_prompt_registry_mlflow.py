from __future__ import annotations

import pytest
from mlflow.exceptions import MlflowException

from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.prompts.mlflow_backend import MlflowBackend, StoredPrompt
from ai_engineer_lab.prompts.seed_backend import SeedBackend
from ai_engineer_lab.prompts.template import version_key

PLATFORM = "default"
TENANT_A = "org_AAA111"
TENANT_B = "org_BBB222"
WS_A = "org-aaa111"
WS_B = "org-bbb222"


class FakeStore:
    def __init__(self) -> None:
        self.prompts: dict[tuple[str | None, str], dict[int, StoredPrompt]] = {}
        self.production: dict[tuple[str | None, str], int] = {}
        self.failing: set[str | None] = set()
        self.calls = 0

    def add(self, workspace: str | None, name: str, number: int, text: str, *, production: bool = False) -> None:
        stored = StoredPrompt(label=f"v{number}", description=f"{name} d", template=text)
        self.prompts.setdefault((workspace, name), {})[number] = stored
        if production:
            self.production[(workspace, name)] = number

    def _check(self, workspace: str | None) -> None:
        self.calls += 1
        if workspace in self.failing:
            raise MlflowException("registry down")

    def names(self, workspace, kind="template"):
        self._check(workspace)
        return sorted(name for (ws, name) in self.prompts if ws == workspace)

    def versions(self, name, workspace):
        self._check(workspace)
        return {p.label: n for n, p in self.prompts.get((workspace, name), {}).items()}

    def load(self, name, number, workspace):
        self._check(workspace)
        versions = self.prompts.get((workspace, name), {})
        if number is None:
            number = self.production.get((workspace, name))
        return versions.get(number) if number is not None else None


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def store() -> FakeStore:
    return FakeStore()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def backend(store: FakeStore, clock: Clock) -> MlflowBackend:
    settings = get_settings().model_copy(
        update={"prompt_platform_workspace": PLATFORM, "prompt_cache_ttl_seconds": 30.0}
    )
    return MlflowBackend(settings, store=store, clock=clock)


def test_no_version_means_the_production_alias(store, backend) -> None:
    store.add(None, "qa", 1, "old {{ q }}")
    store.add(None, "qa", 2, "new {{ q }}", production=True)

    template = backend.get("qa")

    assert (template.version, template.template, template.description) == ("v2", "new {{ q }}", "qa d")


def test_a_version_label_selects_that_version(store, backend) -> None:
    store.add(None, "qa", 1, "old")
    store.add(None, "qa", 2, "new", production=True)

    assert backend.get("qa", "v1").template == "old"


def test_an_unknown_version_names_the_ones_that_exist(store, backend) -> None:
    store.add(None, "qa", 1, "old", production=True)

    with pytest.raises(KeyError, match=r"Version 'v9' not found for 'qa'. Available: v1"):
        backend.get("qa", "v9")


def test_an_unknown_prompt_or_one_without_a_production_version_is_not_found(store, backend) -> None:
    store.add(None, "unpromoted", 1, "text")

    with pytest.raises(KeyError, match="not found"):
        backend.get("nope")
    with pytest.raises(KeyError, match="not found"):
        backend.get("unpromoted")


def test_an_organizations_own_prompt_wins_over_the_platform_one(store, backend) -> None:
    store.add(PLATFORM, "qa", 1, "platform", production=True)
    store.add(WS_A, "qa", 1, "tenant a", production=True)

    assert backend.get("qa", tenant_id=TENANT_A).template == "tenant a"
    assert backend.get("qa", tenant_id=TENANT_B).template == "platform"


def test_an_organization_without_a_workspace_still_gets_the_platform_prompt(store, backend) -> None:
    store.add(PLATFORM, "qa", 1, "platform", production=True)
    store.failing.add(WS_A)

    assert backend.get("qa", tenant_id=TENANT_A).template == "platform"


def test_a_failing_platform_registry_is_an_error_not_a_miss(store, backend) -> None:
    store.failing.add(PLATFORM)

    with pytest.raises(MlflowException):
        backend.get("qa", tenant_id=TENANT_A)


def test_the_cache_serves_within_the_ttl_and_refreshes_after(store, backend, clock) -> None:
    store.add(None, "qa", 1, "one", production=True)
    assert backend.get("qa").template == "one"
    calls = store.calls

    store.add(None, "qa", 2, "two", production=True)
    clock.now += 29
    assert backend.get("qa").template == "one"
    assert store.calls == calls

    clock.now += 2
    assert backend.get("qa").template == "two"


def test_one_organizations_cached_prompt_is_never_served_to_another(store, backend) -> None:
    store.add(WS_A, "qa", 1, "secret of a", production=True)
    store.add(PLATFORM, "qa", 1, "platform", production=True)

    assert backend.get("qa", tenant_id=TENANT_A).template == "secret of a"
    assert backend.get("qa", tenant_id=TENANT_B).template == "platform"


def test_the_last_loaded_prompt_is_served_while_the_registry_is_down(store, backend, clock) -> None:
    store.add(None, "qa", 1, "one", production=True)
    backend.get("qa")
    store.failing.add(None)
    clock.now += 60

    assert backend.get("qa").template == "one"


def test_a_registry_that_is_down_with_nothing_cached_raises(store, backend) -> None:
    store.failing.add(None)

    with pytest.raises(MlflowException):
        backend.get("qa")


def test_a_miss_is_not_cached(store, backend) -> None:
    with pytest.raises(KeyError):
        backend.get("qa")

    store.add(None, "qa", 1, "now here", production=True)

    assert backend.get("qa").template == "now here"


def test_list_all_merges_the_organizations_and_the_platforms_names(store, backend) -> None:
    store.add(PLATFORM, "qa", 1, "x", production=True)
    store.add(WS_A, "mine", 1, "y", production=True)
    store.add(WS_B, "theirs", 1, "z", production=True)

    assert backend.list_all(TENANT_A) == ["mine", "qa"]


def test_list_versions_sorts_numerically(store, backend) -> None:
    for number in (1, 2, 10):
        store.add(None, "qa", number, "x")

    assert backend.list_versions("qa") == ["v1", "v2", "v10"]


def test_version_key_orders_v10_after_v2_and_v0_first() -> None:
    assert sorted(["v10", "v2", "v0", "v1"], key=version_key) == ["v0", "v1", "v2", "v10"]


def test_the_seed_backend_picks_the_newest_version_by_number() -> None:
    assert SeedBackend().get("qa").version == "v3"
    assert SeedBackend().list_versions("qa") == ["v1", "v2", "v3"]


def test_a_template_cannot_reach_python_internals() -> None:
    from jinja2.exceptions import SecurityError

    from ai_engineer_lab.prompts.template import PromptTemplate

    hostile = PromptTemplate("x", "v1", "", "{{ ''.__class__.__mro__[1].__subclasses__() }}")

    with pytest.raises(SecurityError):
        hostile.render({})


def test_a_template_with_loops_and_conditions_still_renders() -> None:
    from ai_engineer_lab.prompts.template import PromptTemplate

    template = PromptTemplate("x", "v1", "", "{% for i in items %}{{ i }}{% if loop.last %}.{% else %},{% endif %}{% endfor %}")

    assert template.render({"items": [1, 2, 3]}) == "1,2,3."


def test_check_template_refuses_what_cannot_be_parsed_or_what_the_sandbox_refuses() -> None:
    from jinja2 import TemplateSyntaxError
    from jinja2.sandbox import SecurityError

    from ai_engineer_lab.prompts.template import check_template

    check_template("Hello {{ name }} {% if x %}a{% endif %}")
    check_template("{{ 1 / n }} {{ obj.attr }}")  # fails on empty values, which proves nothing about real ones
    with pytest.raises(TemplateSyntaxError):
        check_template("{% if %}")
    with pytest.raises(SecurityError):
        check_template("{{ ''.__class__.__mro__ }}")


def test_invalidate_drops_one_organizations_cache_and_no_other(store, backend, clock) -> None:
    store.add(WS_A, "qa", 1, "a one", production=True)
    store.add(PLATFORM, "qa", 1, "platform one", production=True)
    assert backend.get("qa", tenant_id=TENANT_A).template == "a one"
    assert backend.get("qa", tenant_id=TENANT_B).template == "platform one"
    store.add(WS_A, "qa", 2, "a two", production=True)
    store.add(PLATFORM, "qa", 2, "platform two", production=True)

    backend.invalidate(TENANT_A)

    assert backend.get("qa", tenant_id=TENANT_A).template == "a two"
    assert backend.get("qa", tenant_id=TENANT_B).template == "platform one"  # still within its cache time


def test_the_registry_facade_invalidates_the_backend_it_uses(monkeypatch) -> None:
    from ai_engineer_lab.prompts import registry

    seen: list = []
    monkeypatch.setattr(registry, "_backend", lambda: type("B", (), {"invalidate": lambda self, tenant: seen.append(tenant)})())

    registry.invalidate("org_X")

    assert seen == ["org_X"]
    monkeypatch.setattr(registry, "_backend", lambda: object())
    registry.invalidate("org_X")  # a backend with no cache (the seed one) has nothing to drop
