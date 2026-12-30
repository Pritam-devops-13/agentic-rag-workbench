"""The YAML prompts under ``prompts/seed/``.

They are the input of ``scripts/seed_prompts.py`` (which registers them in MLflow) and the ``seed`` backend that
tests and CI read, so neither needs a live MLflow. Nothing at runtime falls back to them.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

import yaml  # type: ignore[import-untyped]

from ai_engineer_lab.prompts.registry import PromptBackend
from ai_engineer_lab.prompts.template import PromptTemplate, version_key

_SEED_DIR = Path(__file__).parent / "seed"
_TEMPLATES_DIR = _SEED_DIR / "templates"
_AGENTS_DIR = _SEED_DIR / "agents"
_DEFINITIONS_DIR = _SEED_DIR / "agent_definitions"
_YAML_GLOB = "*.yaml"


def _load_versioned(path: Path) -> PromptTemplate:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return PromptTemplate(
        name=data["name"],
        version=data.get("version", "v1"),
        description=data.get("description", ""),
        template=data["template"].strip(),
    )


def _load_legacy(path: Path) -> PromptTemplate:
    """Load old-style flat YAML (no version field) as v0.

    Converts Python {var} placeholders to Jinja2 {{ var }} so all templates
    share one render path.
    """
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw = data["template"].strip()
    # convert {var} → {{ var }}, leaving already-Jinja2 {{ }} untouched
    jinja_template = re.sub(
        r"(?<!\{)\{([a-zA-Z_]\w*)\}(?!\})", r"{{ \1 }}", raw, flags=re.ASCII
    )
    return PromptTemplate(
        name=data["name"],
        version="v0",
        description=data.get("description", ""),
        template=jinja_template,
    )


@lru_cache(maxsize=1)
def seed_templates() -> dict[str, dict[str, PromptTemplate]]:
    """Every seed prompt as ``{name: {version label: template}}``; a flat file is that name's only version, v0."""
    found: dict[str, dict[str, PromptTemplate]] = {}
    for path in sorted(_TEMPLATES_DIR.glob(_YAML_GLOB)):
        template = _load_versioned(path)
        found.setdefault(template.name, {})[template.version] = template
    for path in sorted(_SEED_DIR.glob(_YAML_GLOB)):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "name" in data and data["name"] not in found:
            found[data["name"]] = {"v0": _load_legacy(path)}
    return found


@lru_cache(maxsize=1)
def seed_agent_prompts() -> dict[str, dict[str, PromptTemplate]]:
    """The agents' own prompts (``prompts/seed/agents``), same shape. Registered with ``kind=agent``, so the
    prompt lab never lists them."""
    found: dict[str, dict[str, PromptTemplate]] = {}
    for path in sorted(_AGENTS_DIR.glob(_YAML_GLOB)):
        template = _load_versioned(path)
        found.setdefault(template.name, {})[template.version] = template
    return found


@lru_cache(maxsize=1)
def seed_agent_definitions() -> dict[str, dict[str, tuple[PromptTemplate, dict]]]:
    """Agent definitions (``prompts/seed/agent_definitions``): ``{name: {label: (instructions, spec fields)}}``.

    The spec fields are what goes in the ``agent.spec`` tag; the file's description is the spec's description."""
    found: dict[str, dict[str, tuple[PromptTemplate, dict]]] = {}
    for path in sorted(_DEFINITIONS_DIR.glob(_YAML_GLOB)):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        template = _load_versioned(path)
        spec = {"description": template.description, **data.get("spec", {})}
        found.setdefault(template.name, {})[template.version] = (template, spec)
    return found


def _versions_of(name: str) -> dict[str, PromptTemplate] | None:
    return seed_templates().get(name) or seed_agent_prompts().get(name)


class SeedBackend(PromptBackend):
    def get(self, name: str, version: str | None = None, tenant_id: str | None = None) -> PromptTemplate:
        versions = _versions_of(name)
        if not versions:
            raise KeyError(f"Prompt '{name}' not found")
        if version is None:
            version = max(versions, key=version_key)
        if version not in versions:
            available = ", ".join(sorted(versions, key=version_key))
            raise KeyError(f"Version '{version}' not found for '{name}'. Available: {available}")
        return versions[version]

    def list_versions(self, name: str, tenant_id: str | None = None) -> list[str]:
        return sorted(_versions_of(name) or {}, key=version_key)

    def list_all(self, tenant_id: str | None = None) -> list[str]:
        return sorted(seed_templates())
