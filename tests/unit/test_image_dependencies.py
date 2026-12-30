"""The API image installs from pyproject.toml, so every package our code imports must be there.

``docker/Dockerfile.agent`` runs ``pip install .``, which installs only what
``pyproject.toml`` declares (plus what those packages require). The local venv is built from
``requirements.txt`` and holds more, so an import missing from ``pyproject.toml`` works in
every local test and then crashes the container at startup with ``ModuleNotFoundError``.

This starts a clean interpreter, imports the app the way uvicorn does, then reads the source of
every first-party module that was loaded and checks that each third-party package it imports
would have been installed in the image. Only *our* imports are checked: a library's own optional
imports (``brotli``, ``psutil``) are that library's business.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
import tomllib
from importlib.metadata import PackageNotFoundError, packages_distributions, requires
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]

# Importing ai_engineer_lab.api.main loads the routers and middleware; the schema warm-up imports the store
# factories lazily when the lifespan runs, so load those too. The relay, the workers and the broker
# provisioning script run from this same image (docker/docker-compose.messaging.yml), and the workers
# import their job handlers lazily, so load those as well. None of this touches a database or a broker.
_LOAD_THE_APP = """
import json, sys
import ai_engineer_lab.api.main
from ai_engineer_lab.api.schema_warmup import _warmups
_warmups()
import ai_engineer_lab.messaging.provisioning, ai_engineer_lab.messaging.relay, ai_engineer_lab.messaging.worker
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.jobs.registry import load_handlers
load_handlers(get_settings())
origins = {}
for name, module in list(sys.modules.items()):
    origin = getattr(getattr(module, "__spec__", None), "origin", None)
    if origin and origin not in ("built-in", "frozen"):
        origins[name] = origin
print(json.dumps(origins))
"""


def _declared() -> list[Requirement]:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    return [Requirement(text) for text in project["dependencies"]]


def _installed_by_pip_install_dot() -> set[str]:
    """Distributions pyproject.toml pulls in: direct dependencies and what they require.

    Extras a parent asks for (``psycopg[binary]``) are followed; extras nobody asks for are not.
    Environment markers are ignored, which can only make the set larger.
    """
    seen: set[tuple[str, frozenset[str]]] = set()
    stack = [(canonicalize_name(r.name), frozenset(r.extras)) for r in _declared()]
    while stack:
        name, extras = stack.pop()
        if (name, extras) in seen:
            continue
        seen.add((name, extras))
        try:
            requirements = requires(name) or []
        except PackageNotFoundError:
            continue
        for text in requirements:
            requirement = Requirement(text)
            marker = str(requirement.marker) if requirement.marker else ""
            if "extra" in marker:
                wanted = {
                    canonicalize_name(e)
                    for e in re.findall(r"extra\s*==\s*['\"]([^'\"]+)['\"]", marker)
                }
                if not wanted & {canonicalize_name(e) for e in extras}:
                    continue
            stack.append((canonicalize_name(requirement.name), frozenset(requirement.extras)))
    return {name for name, _ in seen}


def _first_party_files_loaded() -> tuple[list[Path], set[str]]:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT / "src"), str(ROOT)])}
    result = subprocess.run(
        [sys.executable, "-W", "ignore", "-c", _LOAD_THE_APP],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, f"importing the app failed:\n{result.stderr[-2000:]}"
    origins = json.loads(result.stdout.strip().splitlines()[-1])
    files = [
        Path(origin)
        for origin in origins.values()
        if origin.endswith(".py") and "site-packages" not in origin and ROOT in Path(origin).parents
    ]
    first_party_names = {name.split(".")[0] for name, o in origins.items() if Path(o) in files}
    return files, first_party_names


def _imported_top_level_names(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


def test_every_package_our_code_imports_is_installed_by_the_image() -> None:
    installed = _installed_by_pip_install_dot()
    owners = packages_distributions()
    files, first_party = _first_party_files_loaded()
    assert files, "no first-party modules were loaded; the check would be vacuous"

    missing: dict[str, list[str]] = {}
    for path in files:
        for module in _imported_top_level_names(path):
            if module in sys.stdlib_module_names or module in first_party or module == "__future__":
                continue
            distributions = {canonicalize_name(d) for d in owners.get(module, [])}
            if distributions and not distributions & installed:
                missing.setdefault(module, []).append(str(path.relative_to(ROOT)))

    assert not missing, (
        "imported by our code but not installed by `pip install .` "
        f"(add the package to pyproject.toml dependencies): {missing}"
    )


def test_prometheus_client_is_a_declared_dependency() -> None:
    # src/ai_engineer_lab/api/metrics.py imports it directly, so it must not rely on another package pulling it in.
    assert "prometheus-client" in {canonicalize_name(r.name) for r in _declared()}
