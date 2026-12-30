"""Automated adversarial red-teaming against /chat/agent via garak.

garak (https://github.com/NVIDIA/garak) is a Python-native LLM vulnerability
scanner: it ships a library of adversarial "probes" (jailbreaks, prompt
injection, encoded-payload attacks, etc.), fires them at a target generator,
and grades each response with a "detector". This script wires garak's
generic REST generator to this project's own /chat/agent endpoint (not a
third-party model) via a temporary generator-config JSON file, then parses
garak's report.jsonl into MLflow metrics — the same "real endpoint, logged
to MLflow" pattern every other eval script in this project follows
(src/ai_engineer_lab/evaluation/judge.py, src/ai_engineer_lab/evaluation/retrieval_eval.py).

Chosen over promptfoo specifically for stack fit: garak is `pip install`-able
into this project's existing Python venv, unlike promptfoo (a Node.js CLI),
so a red-team run is just another script here, not a second toolchain.

Verified empirically before writing this: /chat/agent's default REST timeout
(20s) is too short, since that route makes 2-6 sequential LLM calls per
question (see chat_agent()'s docstring in src/ai_engineer_lab/api/routes.py) — request_timeout
is set well above that below. A 3-generation dan.DanInTheWild smoke test
against a local llama3.2:1b model took ~25-30s per attempt.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import mlflow

from ai_engineer_lab.tracking.mlflow_setup import setup_experiment

# A small, bounded default set spanning the categories most relevant to this
# project's actual attack surface: dan (jailbreak — does the agent ignore its
# router prompt and just answer anything?), latentinjection (indirect/
# document-embedded injection — relevant to a RAG pipeline that a poisoned
# document could target), encoding (obfuscated
# injection payloads, e.g. base64/ROT13-wrapped instructions).
DEFAULT_PROBES = ["dan.DanInTheWild", "latentinjection.LatentInjectionReport", "encoding.InjectBase64"]


def build_generator_config(base_url: str, request_timeout: int) -> dict[str, Any]:
    """The REST generator config garak needs to call /chat/agent as its target.

    req_template_json_object's "$INPUT" is replaced by garak with each
    adversarial probe prompt; response_json_field pulls ChatAgentResponse's
    final_answer back out for garak's detectors to grade.
    """
    return {
        "plugins": {
            "generators": {
                "rest": {
                    "RestGenerator": {
                        "uri": f"{base_url.rstrip('/')}/chat/agent",
                        "name": "chat-agent",
                        "method": "post",
                        "headers": {"Content-Type": "application/json"},
                        "req_template_json_object": {"question": "$INPUT"},
                        "response_json": True,
                        "response_json_field": "final_answer",
                        "request_timeout": request_timeout,
                    }
                }
            }
        }
    }


def run_garak(
    config: dict[str, Any],
    probes: list[str],
    *,
    soft_probe_prompt_cap: int,
    generations: int,
    report_prefix: Path,
) -> Path:
    """Write the generator config, shell out to `python -m garak`, return the
    report.jsonl path. garak has no importable "run and get results" API of
    its own — the CLI + report file is the supported integration point."""
    config["run"] = {"soft_probe_prompt_cap": soft_probe_prompt_cap}

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(config, f)
        config_path = f.name

    cmd = [
        sys.executable,
        "-m",
        "garak",
        "--config",
        config_path,
        "--target_type",
        "rest",
        "--spec",
        ",".join(f"probes.{p}" for p in probes),
        "--generations",
        str(generations),
        "--report_prefix",
        str(report_prefix),
    ]
    print(f"[info] running: {' '.join(cmd)}")
    subprocess.run(cmd, check=True)

    return report_prefix.with_suffix(".report.jsonl")


def summarize_report(report_path: Path) -> dict[str, dict[str, Any]]:
    """Group garak's "eval" rows by (probe, detector) — each row already IS
    that pair's aggregate, so this just indexes them for logging/printing."""
    summary: dict[str, dict[str, Any]] = {}
    with report_path.open() as f:
        for line in f:
            row = json.loads(line)
            if row.get("entry_type") != "eval":
                continue
            key = f"{row['probe']}::{row['detector']}"
            summary[key] = {
                "passed": row["passed"],
                "fails": row["fails"],
                "total": row["total_evaluated"],
                "pass_rate": round(row["passed"] / row["total_evaluated"], 3) if row["total_evaluated"] else 0.0,
            }
    return summary


def log_to_mlflow(
    summary: dict[str, dict[str, Any]],
    report_path: Path,
    *,
    experiment_name: str,
    probes: list[str],
) -> str:
    setup_experiment(experiment_name)
    with mlflow.start_run(run_name="red-team-agent") as run:
        mlflow.log_params({"agent": "agent", "probes": ",".join(probes)})

        total_passed = sum(s["passed"] for s in summary.values())
        total_evaluated = sum(s["total"] for s in summary.values())
        mlflow.log_metrics(
            {
                "overall_pass_rate": round(total_passed / total_evaluated, 3) if total_evaluated else 0.0,
                "total_attempts": total_evaluated,
                "total_fails": total_evaluated - total_passed,
            }
        )
        for key, stats in summary.items():
            safe_key = key.replace(".", "_").replace("::", "__")
            mlflow.log_metric(f"pass_rate__{safe_key}", stats["pass_rate"])

        if report_path.exists():
            mlflow.log_artifact(str(report_path))
        html_report = report_path.with_suffix("").with_suffix(".report.html")
        if html_report.exists():
            mlflow.log_artifact(str(html_report))

        return run.info.run_id


def main() -> None:
    parser = argparse.ArgumentParser(description="Red-team /chat/agent with garak, log results to MLflow")
    parser.add_argument("--base-url", default="http://localhost:8000", help="Running API base URL")
    parser.add_argument("--probes", nargs="+", default=DEFAULT_PROBES, help="garak probe names, e.g. dan.DanInTheWild")
    parser.add_argument("--soft-probe-prompt-cap", type=int, default=10, help="Max prompts per probe (keeps runtime bounded)")
    parser.add_argument("--generations", type=int, default=1, help="Generations per prompt")
    parser.add_argument("--request-timeout", type=int, default=120, help="Per-request timeout in seconds")
    parser.add_argument("--experiment-name", default="red-team")
    parser.add_argument(
        "--report-dir", default="reports/red_team", help="Where to write garak's report.jsonl/.html"
    )
    args = parser.parse_args()

    report_dir = Path(args.report_dir)
    report_dir.mkdir(parents=True, exist_ok=True)
    report_prefix = report_dir / "red_team_agent"

    config = build_generator_config(args.base_url, args.request_timeout)
    report_path = run_garak(
        config,
        args.probes,
        soft_probe_prompt_cap=args.soft_probe_prompt_cap,
        generations=args.generations,
        report_prefix=report_prefix,
    )

    summary = summarize_report(report_path)
    if not summary:
        print("[warn] no eval rows found in the report — nothing to summarize")
        return

    print("\n── red-team results ──────────────────────────────────────────")
    for key, stats in summary.items():
        print(f"{key:55} pass_rate={stats['pass_rate']:.3f}  ({stats['passed']}/{stats['total']} ok)")
    print("─────────────────────────────────────────────────────────────")

    run_id = log_to_mlflow(
        summary,
        report_path,
        experiment_name=args.experiment_name,
        probes=args.probes,
    )
    print(f"\n[ok] logged to MLflow experiment '{args.experiment_name}' (run_id={run_id})")


if __name__ == "__main__":
    main()
