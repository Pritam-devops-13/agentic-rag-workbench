from __future__ import annotations

import re
from dataclasses import dataclass

from jinja2 import BaseLoader, Undefined
from jinja2.sandbox import SandboxedEnvironment, SecurityError

# Sandboxed because an organization's own registry workspace can hold templates: their text must never be able to
# reach Python internals (``{{ ''.__class__.__mro__ }}``) on this server.
_jinja_env = SandboxedEnvironment(loader=BaseLoader(), undefined=Undefined, trim_blocks=True, lstrip_blocks=True)
_DOUBLE_VAR_PATTERN = re.compile(r"\{\{\s*([a-zA-Z_]\w*)\s*\}\}", re.ASCII)
_SINGLE_VAR_PATTERN = re.compile(r"(?<!\{)\{\s*([a-zA-Z_]\w*)\s*\}(?!\})", re.ASCII)


@dataclass(frozen=True)
class PromptTemplate:
    name: str
    version: str
    description: str
    template: str

    @property
    def variables(self) -> list[str]:
        """Variable names used in the template (supports balanced {var} and {{ var }} syntax)."""
        found = set(_DOUBLE_VAR_PATTERN.findall(self.template))
        found.update(_SINGLE_VAR_PATTERN.findall(self.template))
        return sorted(found)

    def render(self, variables: dict) -> str:
        return _jinja_env.from_string(self.template).render(**variables)

    def format(self, **kwargs: str) -> str:
        """Backward-compatible alias for render() — supports callers using .format(**vars)."""
        return self.render(kwargs)

    @property
    def lineage_tag(self) -> str:
        return f"{self.name}:{self.version}"


def version_key(label: str) -> tuple[int, str]:
    """Sort key for version labels, so that v10 comes after v2."""
    digits = label[1:] if label[:1] in ("v", "V") else label
    return (int(digits), label) if digits.isdigit() else (-1, label)


def check_template(text: str) -> None:
    """Raise a ``jinja2.TemplateError`` when ``text`` cannot be parsed, or when the sandbox refuses it.

    The refusal comes from a dry render with every simple variable set to empty text, so that a template reaching into
    Python internals (``{{ ''.__class__ }}``) is stopped when it is saved, not at the first request that uses it. Any
    other failure of that dry render is ignored: empty text may legitimately not suit a template (``{{ 1 / n }}``), and
    only a template that cannot be parsed or is refused by the sandbox is known to be wrong."""
    _jinja_env.parse(text)
    names = PromptTemplate("", "", "", text).variables
    try:
        _jinja_env.from_string(text).render(**dict.fromkeys(names, ""))
    except SecurityError:
        raise
    except Exception:
        pass
