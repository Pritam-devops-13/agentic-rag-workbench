"""Sync local QA datasets and production failures into
MLflow's native Evaluation Datasets (mlflow.genai.datasets).

Usage:
    python scripts/sync_eval_dataset.py qa --version v3
    python scripts/sync_eval_dataset.py traces --experiment experiment-chat
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from ai_engineer_lab.datasets.mlflow_eval_datasets import sync_production_failures, sync_qa_dataset


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    qa_parser = subparsers.add_parser("qa", help="Sync a local qa_dataset_<version> into MLflow")
    qa_parser.add_argument("--version", required=True, help="Dataset version, e.g. v3")
    qa_parser.add_argument("--prompt-name", default="qa")
    qa_parser.add_argument("--dataset-name", default=None, help="MLflow dataset name (default: qa-<version>)")
    qa_parser.add_argument("--experiment", default="qa-eval-datasets")

    traces_parser = subparsers.add_parser(
        "traces", help="Pull judged production failures into a review-queue dataset"
    )
    traces_parser.add_argument("--experiment", required=True, help="MLflow experiment to pull traces from")
    traces_parser.add_argument("--dataset-name", default="production-regression-queue")
    traces_parser.add_argument("--max-results", type=int, default=500)

    args = parser.parse_args()

    if args.command == "qa":
        dataset, record_count = sync_qa_dataset(
            dataset_version=args.version,
            prompt_name=args.prompt_name,
            dataset_name=args.dataset_name,
            experiment_name=args.experiment,
        )
        print(
            f"[ok] Synced {record_count} record(s) from qa_dataset_{args.version} -> "
            f"MLflow dataset '{dataset.name}' ({dataset.dataset_id})"
        )

    elif args.command == "traces":
        dataset, flagged_count = sync_production_failures(
            experiment_name=args.experiment,
            dataset_name=args.dataset_name,
            max_results=args.max_results,
        )
        print(
            f"[ok] Judged production traces from '{args.experiment}', "
            f"flagged {flagged_count} failure(s) -> MLflow dataset '{dataset.name}' ({dataset.dataset_id})"
        )


if __name__ == "__main__":
    main()
