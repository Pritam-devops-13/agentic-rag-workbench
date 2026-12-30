"""Putting the repo's default prompts into the MLflow registry's platform workspace.

The defaults are the YAML files under ``prompts/seed``: the prompt lab's templates, the prompts the built-in agent is
made of, and the starter agent. The registry is what the app reads at run time, so an environment works only once these
are in it. ``services/bootstrap.py`` does this on every start, and ``scripts/seed_prompts.py`` does it by hand.

It is safe to repeat. A version already in the registry (matched by its ``vN`` label) is skipped. A prompt seen for the
first time gets its ``production`` alias on its newest version. After that the alias is never moved, because someone may
have promoted or rolled back on purpose, with two exceptions that are asked for by name:

* ``promote``: move these prompts' alias to their newest seed version now (the script's ``--promote``).
* ``promote_on_release``: move them when the seed holds a version newer than the one this step last promoted, once per
  release. The version last promoted is remembered in the prompt's ``seed.promoted`` tag, so a rollback made afterwards
  stands until the next release brings a newer version.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from typing import Any

from mlflow import MlflowClient

from ai_engineer_lab.agents.catalog import AgentCatalog
from ai_engineer_lab.agents.spec import KIND, SPEC_TAG, parse_spec
from ai_engineer_lab.agents.versioning import MlflowSnapshotStore, SnapshotStore, ensure_snapshot
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.prompts.mlflow_backend import PRODUCTION_ALIAS, MlflowPromptStore, PromptStore
from ai_engineer_lab.prompts.seed_backend import (
    seed_agent_definitions,
    seed_agent_prompts,
    seed_templates,
)
from ai_engineer_lab.prompts.template import PromptTemplate, version_key
from ai_engineer_lab.tracking.workspaces import named_mlflow_workspace

PROMOTED_TAG = "seed.promoted"


class UnknownSeedPrompt(ValueError):
    """A name given to promote is not one of the seed prompts."""


@dataclass
class SeedReport:
    registered: list[str] = field(default_factory=list)  # "name:label"
    skipped: list[str] = field(default_factory=list)
    aliases_set: list[str] = field(default_factory=list)  # prompts given their first production alias
    promoted: list[str] = field(default_factory=list)  # prompts whose alias was moved to a newer seed version
    snapshots: list[str] = field(default_factory=list)


Seeds = dict[str, tuple[str, dict[str, tuple[PromptTemplate, dict[str, str]]]]]


def promote_names(settings: Settings) -> list[str]:
    """The prompts to promote once per release, from the comma-separated ``PROMPT_SEED_PROMOTE`` setting."""
    return [name.strip() for name in settings.prompt_seed_promote.split(",") if name.strip()]


def _checked_spec(name: str, spec: dict) -> str:
    """The ``agent.spec`` tag value, refusing to register a spec the server would later reject."""
    raw = json.dumps(spec, sort_keys=True)
    parse_spec(name, raw)
    return raw


def collect_seeds() -> Seeds:
    """Every seed prompt as ``{name: (kind, {label: (template, tags beyond the common ones)})}``."""
    seeds: Seeds = {}
    for name, versions in seed_templates().items():
        seeds[name] = ("template", {label: (tpl, {}) for label, tpl in versions.items()})
    for name, versions in seed_agent_prompts().items():
        seeds[name] = ("agent", {label: (tpl, {}) for label, tpl in versions.items()})
    for name, def_versions in seed_agent_definitions().items():
        seeds[name] = (
            KIND,
            {
                label: (tpl, {SPEC_TAG: _checked_spec(name, spec)})
                for label, (tpl, spec) in def_versions.items()
            },
        )
    return seeds


@dataclass(frozen=True)
class _SeedContext:
    settings: Settings
    workspace: str
    dry_run: bool
    promote: Collection[str]
    promote_on_release: Collection[str]
    client: Any
    store: PromptStore
    report: SeedReport
    say: Callable[[str], None]


def _register_missing_versions(
    ctx: _SeedContext,
    name: str,
    kind: str,
    versions: dict[str, tuple[PromptTemplate, dict[str, str]]],
    existing: dict[str, int],
) -> dict[str, int]:
    numbers = dict(existing)
    for label in sorted(versions, key=version_key):
        if label in existing:
            ctx.say(f"  skip      {name}:{label} (already v{existing[label]} in the registry)")
            ctx.report.skipped.append(f"{name}:{label}")
            continue
        if ctx.dry_run:
            ctx.say(f"  register  {name}:{label}")
            continue
        template, extra_tags = versions[label]
        created = ctx.client.register_prompt(
            name=name,
            template=template.template,
            commit_message=f"seed {label}",
            tags={
                "kind": kind,
                "template.version": label,
                "template.description": template.description,
                **extra_tags,
            },
        )
        numbers[label] = int(created.version)
        ctx.say(f"  register  {name}:{label} -> registry version {numbers[label]}")
        ctx.report.registered.append(f"{name}:{label}")
    return numbers


def _set_seed_alias(
    ctx: _SeedContext,
    name: str,
    kind: str,
    versions: dict[str, tuple[PromptTemplate, dict[str, str]]],
    existing: dict[str, int],
    numbers: dict[str, int],
) -> None:
    newest = max(versions, key=version_key)
    first_seen = not existing
    if first_seen and not ctx.dry_run:
        ctx.client.set_prompt_alias(name, PRODUCTION_ALIAS, numbers[newest])
        ctx.client.set_prompt_tag(name, PROMOTED_TAG, newest)
        ctx.say(f"  alias     {name}@{PRODUCTION_ALIAS} -> registry version {numbers[newest]}")
        ctx.report.aliases_set.append(name)
        return
    if not first_seen and set(versions) - set(existing):
        note = "handled below" if (name in ctx.promote or name in ctx.promote_on_release) else "left where it was"
        ctx.say(f"  note      {name}: new versions added; the {PRODUCTION_ALIAS} alias was {note}")
    if first_seen or not (name in ctx.promote or name in ctx.promote_on_release):
        return
    if name not in ctx.promote and _promoted_label(ctx.client, name) == newest:
        ctx.say(f"  keep      {name}@{PRODUCTION_ALIAS}: {newest} was already promoted by a release; left alone")
        return
    if ctx.dry_run:
        ctx.say(f"  promote   {name}@{PRODUCTION_ALIAS} -> {newest} (dry run)")
        return
    if kind == "template" and name in ctx.settings.prompt_promotion_datasets:
        from ai_engineer_lab.evaluation.prompt_drift import require_passing_evaluation

        require_passing_evaluation(
            ctx.settings, workspace=ctx.workspace, name=name, version=numbers[newest], store=ctx.store
        )
    ctx.client.set_prompt_alias(name, PRODUCTION_ALIAS, numbers[newest])
    ctx.client.set_prompt_tag(name, PROMOTED_TAG, newest)
    ctx.say(f"  promote   {name}@{PRODUCTION_ALIAS} -> {newest} (registry version {numbers[newest]})")
    ctx.report.promoted.append(name)


def _snapshot_seeded_agents(
    settings: Settings,
    store: PromptStore,
    uri: str,
    snapshots: SnapshotStore | None,
    *,
    git_sha: str,
    report: SeedReport,
    say: Callable[[str], None],
) -> None:
    # The LoggedModel snapshot of each seeded agent's production version, made here and never while serving a
    # request. Inside the platform workspace the catalog reads "the workspace in use", which is that one.
    catalog = AgentCatalog(settings, store)
    snapshotter = snapshots or MlflowSnapshotStore(uri)
    for name in sorted(seed_agent_definitions()):
        definition = catalog.get(name)
        model_id, created = ensure_snapshot(definition, snapshotter, git_sha=git_sha)
        say(f"  {'snapshot ' if created else 'skip     '} {name}:v{definition.version} -> {model_id}")
        if created:
            report.snapshots.append(name)


def seed_registry(
    settings: Settings,
    *,
    workspace: str | None = None,
    dry_run: bool = False,
    promote: Collection[str] = (),
    promote_on_release: Collection[str] = (),
    client: Any = None,
    store: PromptStore | None = None,
    snapshots: SnapshotStore | None = None,
    git_sha: str = "unknown",
    say: Callable[[str], None] = print,
) -> SeedReport:
    """Register the seed prompts; see the module docstring for what is and is not touched."""
    seeds = collect_seeds()
    unknown = sorted(set(promote) - set(seeds))
    if unknown:
        raise UnknownSeedPrompt(f"no seed prompt named {', '.join(unknown)}")

    uri = settings.mlflow_tracking_uri
    client = client or MlflowClient(tracking_uri=uri, registry_uri=uri)
    store = store or MlflowPromptStore(uri)
    workspace = workspace or settings.prompt_platform_workspace
    report = SeedReport()
    ctx = _SeedContext(
        settings=settings,
        workspace=workspace,
        dry_run=dry_run,
        promote=promote,
        promote_on_release=promote_on_release,
        client=client,
        store=store,
        report=report,
        say=say,
    )
    say(f"registry: {uri}  workspace: {workspace}{'  (dry run)' if dry_run else ''}")
    for name in sorted(set(promote_on_release) - set(seeds)):
        say(f"  note      PROMPT_SEED_PROMOTE names {name}, which is not a seed prompt; ignored")

    with named_mlflow_workspace(workspace):
        for name, (kind, versions) in sorted(seeds.items()):
            existing = store.versions(name, None)
            numbers = _register_missing_versions(ctx, name, kind, versions, existing)
            _set_seed_alias(ctx, name, kind, versions, existing, numbers)
        if dry_run:
            return report
        _snapshot_seeded_agents(
            settings, store, uri, snapshots, git_sha=git_sha, report=report, say=say
        )
    return report


def _promoted_label(client: Any, name: str) -> str | None:
    """The seed version a release last promoted for this prompt, if one has."""
    prompt = client.get_prompt(name)
    return (prompt.tags or {}).get(PROMOTED_TAG) if prompt is not None else None
