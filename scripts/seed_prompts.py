"""Register the prompts under src/ai_engineer_lab/prompts/seed/ in the MLflow Prompt Registry, by hand.

The same thing runs on every start of the stack (``python -m ai_engineer_lab.services.bootstrap prompts``, part of
``app-init``), so this is for trying it, for a dry run, or for promoting a prompt on the spot:

    python scripts/seed_prompts.py --dry-run                 # show what would change, change nothing
    python scripts/seed_prompts.py                           # register into the platform workspace
    python scripts/seed_prompts.py --promote agent_step      # also make the newest seed version of these live now

Rules, in src/ai_engineer_lab/prompts/seeding.py: a version already registered is skipped; a prompt seen for the first
time gets its ``production`` alias on its newest version; after that an alias moves only for a prompt named by
``--promote``, or one listed in PROMPT_SEED_PROMOTE when the seed holds a newer version than the last one promoted.
"""

from __future__ import annotations

import argparse
import os
import subprocess

from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.prompts.seeding import UnknownSeedPrompt, promote_names, seed_registry


def _git_sha() -> str:
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True)
        return out.stdout.strip() or os.environ.get("GIT_SHA", "unknown")
    except (OSError, subprocess.CalledProcessError):
        return os.environ.get("GIT_SHA", "unknown")


def main() -> None:
    parser = argparse.ArgumentParser(description="Register the seed prompts in the MLflow Prompt Registry")
    parser.add_argument("--workspace", help="MLflow workspace (default: PROMPT_PLATFORM_WORKSPACE)")
    parser.add_argument("--dry-run", action="store_true", help="print what would change, change nothing")
    parser.add_argument("--promote", nargs="+", metavar="NAME", default=[], help="also move the production alias of these prompts to their newest seed version")
    args = parser.parse_args()

    settings = get_settings()
    try:
        seed_registry(
            settings,
            workspace=args.workspace,
            dry_run=args.dry_run,
            promote=args.promote,
            promote_on_release=promote_names(settings),
            git_sha=_git_sha(),
        )
    except UnknownSeedPrompt as exc:
        parser.error(f"--promote: {exc}")


if __name__ == "__main__":
    main()
