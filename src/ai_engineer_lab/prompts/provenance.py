"""Which prompt versions a piece of behaviour came from, recorded and compared.

An agent's behaviour is its own version (instructions, tools, model) *and* the stage prompts the agent code is built on
(``agent_step``, ``agent_router`` and so on), which change on their own schedule: a release promotes a new one. So what ran
has to be written down where it ran, as ``prompt.<name> = <version label>`` tags: on each trace (routes.py), on each
judge run and each evaluation run. With that written down:

* traces of one stage prompt version can be told from another's, to see what a release changed;
* a score is known to belong to the versions it was measured under, and ``stale_prompts`` says when it no longer does.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Collection, Mapping

from ai_engineer_lab.prompts import registry
from ai_engineer_lab.prompts.seed_backend import seed_agent_prompts

logger = logging.getLogger(__name__)

TAG_PREFIX = "prompt."
_TAG_KEY = re.compile(r"^prompt\.([a-z][a-z0-9_-]*)$")
_METRIC_UNSAFE = re.compile(r"[^A-Za-z0-9_.\-/ :]")


def stage_prompt_tags(versions: Mapping[str, str] | None) -> dict[str, str]:
    """``{"agent_step": "v2"}`` as the tags ``{"prompt.agent_step": "v2"}``; nothing for no versions."""
    return {f"{TAG_PREFIX}{name}": label for name, label in (versions or {}).items() if label}


def versions_from_tags(tags: Mapping[str, str] | None) -> dict[str, str]:
    """The stage prompt versions among some tags: the inverse of ``stage_prompt_tags``."""
    found: dict[str, str] = {}
    for key, value in (tags or {}).items():
        match = _TAG_KEY.match(key)
        if match and value:
            found[match.group(1)] = value
    return found


def current_stage_versions(tenant_id: str | None = None, names: Collection[str] | None = None) -> dict[str, str]:
    """The version of each stage prompt that would run now (its production one).

    A prompt that cannot be found is left out rather than guessed. The stage prompts are the ``seed/agents`` ones."""
    found: dict[str, str] = {}
    for name in sorted(names if names is not None else seed_agent_prompts()):
        try:
            found[name] = registry.get(name, tenant_id=tenant_id).version
        except KeyError:
            logger.warning("stage prompt %r is not in the registry; left out of the recorded versions", name)
    return found


def evaluation_provenance(
    tenant_id: str | None = None,
    *,
    prompt: str | None = None,
    agent: str | None = None,
    agent_version: int | None = None,
    model: str | None = None,
) -> dict[str, str]:
    """The tags that say what an evaluation ran under: the stage prompt versions live now, plus the template
    (``name:label``), the agent version, and the model, when the evaluation is of those."""
    tags = stage_prompt_tags(current_stage_versions(tenant_id))
    if prompt:
        tags["eval.prompt"] = prompt
    if agent:
        tags["eval.agent"] = f"{agent}:v{agent_version}" if agent_version else agent
    if model:
        tags["eval.model"] = model
    return tags


def stale_prompts(recorded: Mapping[str, str], current: Mapping[str, str]) -> dict[str, tuple[str | None, str | None]]:
    """Where a recorded set of versions no longer matches the current one: ``{name: (recorded, current)}``.

    A score measured under ``agent_step`` v1 no longer describes the system once v2 is live. A prompt present in only one
    of the two counts as different (``None`` for the side that lacks it)."""
    return {
        name: (recorded.get(name), current.get(name))
        for name in sorted(set(recorded) | set(current))
        if recorded.get(name) != current.get(name)
    }


def sample_groups(sample: Mapping[str, object]) -> list[str]:
    """The groups one judged trace belongs to, for scores per version: its agent version and each stage prompt version.

    Each dimension on its own (not their product), so the number of groups stays small."""
    groups: list[str] = []
    agent, agent_version = sample.get("agent"), sample.get("agent_version")
    if agent and agent_version:
        groups.append(f"agent.{agent}.v{agent_version}")
    versions = sample.get("prompt_versions")
    if isinstance(versions, Mapping):
        groups.extend(f"prompt.{name}.{label}" for name, label in sorted(versions.items()))
    return groups


def score_breakdown(samples: list[dict], scores: Mapping[str, float]) -> dict[str, list[float]]:
    """Judge scores grouped by the version each judged trace ran under: ``{group: [scores]}``.

    ``scores`` is keyed by sample id; a sample with no score (not judged) or with no recorded versions adds to no group."""
    grouped: dict[str, list[float]] = {}
    for sample in samples:
        score = scores.get(sample["sample_id"])
        if score is None:
            continue
        for group in sample_groups(sample):
            grouped.setdefault(group, []).append(score)
    return grouped


def metric_key(prefix: str, group: str) -> str:
    """A metric name for a group (MLflow metric names allow only letters, digits and ``_-. /:``)."""
    return f"{prefix}.{_METRIC_UNSAFE.sub('_', group)}"


def versions_seen(samples: list[dict]) -> dict[str, str]:
    """The stage prompt versions the samples ran under, as ``{name: "v1,v2"}`` (several when the batch spans a release)."""
    seen: dict[str, set[str]] = {}
    for sample in samples:
        versions = sample.get("prompt_versions")
        if isinstance(versions, Mapping):
            for name, label in versions.items():
                seen.setdefault(name, set()).add(label)
    return {name: ",".join(sorted(labels)) for name, labels in sorted(seen.items())}
