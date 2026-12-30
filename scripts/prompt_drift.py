"""Evaluate an MLflow prompt/model against a reviewed, live evaluation dataset."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from mlflow.utils.workspace_context import get_request_workspace

from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.evaluation.prompt_drift import DriftError, run_evaluation


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--dataset", required=True)
    parser.add_argument(
        "--workspace", help="Exact MLflow workspace (defaults to the active/platform workspace)"
    )
    parser.add_argument(
        "--version", type=int, help="Candidate registry version to compare with production"
    )
    parser.add_argument("--model", help="Candidate model endpoint to compare with LLM_MODEL")
    parser.add_argument("--report", type=Path, default=Path("reports/prompt_drift.json"))
    args = parser.parse_args()
    if args.version is not None and args.version < 1:
        parser.error("--version must be a positive registry version number")
    settings = get_settings()
    workspace = args.workspace or get_request_workspace() or settings.prompt_platform_workspace
    try:
        report = run_evaluation(
            settings,
            workspace=workspace,
            name=args.prompt,
            dataset_name=args.dataset,
            version=args.version,
            model=args.model,
            git_sha=os.getenv("GITHUB_SHA", "unknown"),
        )
        # The full report (including questions, answers and reference text) stays in the MLflow workspace.
        public = {
            "run_id": report["run_id"],
            "identity": report["identity"],
            "summary": report["summary"],
            "previous_run_id": report["previous_run_id"],
            "previous_identity": report["previous_identity"],
            "pending_review": report["pending_review"],
        }
        code = 0 if public["summary"]["status"] in ("pass", "baseline") else 1
    except Exception as exc:
        # A provider or tracking failure may contain credential or request text.
        message = (
            str(exc)
            if isinstance(exc, DriftError)
            else f"{type(exc).__name__}: live evaluation could not complete"
        )
        public = {"summary": {"status": "error", "reasons": [message]}}
        code = 2
    args.report.parent.mkdir(parents=True, exist_ok=True)
    formatted = json.dumps(public, indent=2)
    args.report.write_text(formatted + "\n", encoding="utf-8")
    print(formatted)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
