"""Live smoke test of agent evaluation: start one on a staged version, follow it, read the score on the version.

Needs a running API, a worker consuming ``q.eval.judge`` (the compose service ``worker-eval``), a model that answers, and an administrator's access token (read from the environment, never printed):

    export TOKEN=<access token>
    python scripts/smoke_agent_eval.py                  # API at http://localhost:8001
    BASE=http://localhost:8000 python scripts/smoke_agent_eval.py

It creates the agent ``smoke-eval`` in your organization with a live version and a staged one, evaluates the staged
version on three questions, and deletes the agent at the end (set KEEP=1 to leave it). The evaluation asks the model
about 12 times, so on a local model expect a few minutes. Each step prints PASS, FAIL or INFO; paste the whole output back.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = os.environ.get("BASE", "http://localhost:8001").rstrip("/")
TOKEN = os.environ.get("TOKEN", "")
AGENT = "smoke-eval"
JOBS_PATH = "/jobs"
EVAL_AGENT_JOB = "eval.agent"
QUESTIONS = ["What is 12 * 7?", "Name the capital of France.", "Give one tip for writing a clear email."]
WAIT_SECONDS = int(os.environ.get("WAIT", "1800"))
FAILED: list[str] = []


def call(method: str, path: str, body: dict | None = None) -> tuple[int, dict | list | str]:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(BASE + path, data=data, method=method)
    request.add_header("Authorization", f"Bearer {TOKEN}")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=240) as response:
            status, text = response.status, response.read().decode()
    except urllib.error.HTTPError as exc:
        status, text = exc.code, exc.read().decode()
    try:
        return status, json.loads(text)
    except json.JSONDecodeError:
        return status, {"detail": text}


def report(step: str, ok: bool, detail: str = "") -> None:
    if not ok:
        FAILED.append(step)
    print(f"[{'PASS' if ok else 'FAIL'}] {step}" + (f": {detail}" if detail else ""), flush=True)


def info(step: str, detail: str) -> None:
    print(f"[INFO] {step}: {detail}", flush=True)


def finish() -> int:
    if os.environ.get("KEEP") != "1":
        status, _ = call("DELETE", f"/agents/{AGENT}?confirm={AGENT}")
        info("cleanup", f"deleted {AGENT} (HTTP {status})")
    print(f"\n{'ALL PASSED' if not FAILED else 'FAILED: ' + ', '.join(FAILED)}")
    return 1 if FAILED else 0


def _wait_for_job(job_id: str) -> dict:
    deadline = time.time() + WAIT_SECONDS
    last = ""
    job: dict = {}
    while time.time() < deadline:
        _, job = call("GET", f"{JOBS_PATH}/{job_id}")
        progress = f"{job.get('state')} {job.get('progress', {}).get('stage', '')} {job.get('progress', {}).get('done', '')}/{job.get('progress', {}).get('total', '')}"
        if progress != last:
            info("progress", progress)
            last = progress
        if job.get("state") in ("COMPLETED", "FAILED", "CANCELLED"):
            break
        time.sleep(5)
    return job


def _report_evaluation(evaluation: dict) -> None:
    cand, base = evaluation["candidate"], evaluation["baseline"]
    info(
        "v2",
        f"score {cand['mean_score']}, pass {cand['pass_rate']}, failures {cand['failures']}/{cand['n']}, tokens/q {cand['mean_tokens']}",
    )
    info("v1 (live)", f"score {base and base['mean_score']}, failures {base and base['failures']}")
    info(
        "compare",
        f"delta {evaluation['delta']}, wins {evaluation['wins']} losses {evaluation['losses']} ties {evaluation['ties']}",
    )
    info("warnings", "; ".join(evaluation["warnings"]) or "none")
    info("out of date", "; ".join(evaluation["out_of_date"]) or "none")
    info(
        "MLflow",
        f"experiment {evaluation['experiment_id']}, run {evaluation['run_id']} (open it and look for cases.json and one trace per answer)",
    )
    report(
        "9. both versions were scored on every question",
        cand["scored"] == len(QUESTIONS) and base and base["scored"] == len(QUESTIONS),
        f"{cand['scored']} / {base and base['scored']}",
    )
    report("10. it was compared with v1, which was live", evaluation["baseline_version"] == 1)


def main() -> int:
    if not TOKEN:
        print("Set TOKEN to an administrator's access token first.")
        return 2
    print(f"API: {BASE}\n")
    call("DELETE", f"/agents/{AGENT}?confirm={AGENT}")  # a leftover of an earlier run

    body = {"name": AGENT, "description": "Smoke test agent", "instructions": "Answer briefly.", "tools": []}
    status, _ = call("POST", "/agents", body)
    report("1. create the agent (v1 live)", status == 201, f"HTTP {status}")
    if status != 201:
        return finish()
    status, _ = call(
        "POST", f"/agents/{AGENT}/versions", {k: v for k, v in body.items() if k != "name"} | {"instructions": "Answer briefly and politely."}
    )
    report("2. add v2 (staging)", status == 201, f"HTTP {status}")

    status, recent = call("GET", f"/agents/{AGENT}/recent-questions")
    report("3. recent questions are readable", status == 200 and "questions" in recent, f"HTTP {status}: {recent}")

    status, _ = call("POST", JOBS_PATH, {"type": EVAL_AGENT_JOB, "params": {"agent": AGENT, "version": 2, "questions": []}})
    report("4. no questions is refused", status == 422, f"HTTP {status}")

    status, job = call("POST", JOBS_PATH, {"type": EVAL_AGENT_JOB, "params": {"agent": AGENT, "version": 2, "questions": QUESTIONS}})
    report("5. the evaluation is accepted", status in (200, 202), f"HTTP {status}")
    if status not in (200, 202):
        info("body", json.dumps(job)[:300])
        return finish()
    job_id = job["job_id"]

    status, _ = call("POST", JOBS_PATH, {"type": EVAL_AGENT_JOB, "params": {"agent": AGENT, "version": 1, "questions": QUESTIONS}})
    report("6. a second one for the same agent is refused while it runs", status == 409, f"HTTP {status}")

    job = _wait_for_job(job_id)
    report("7. the job completes", job.get("state") == "COMPLETED", f"{job.get('state')} {job.get('error') or ''}")
    if job.get("state") != "COMPLETED":
        return finish()

    status, detail = call("GET", f"/agents/{AGENT}")
    version = next((v for v in detail.get("versions", []) if v["version"] == 2), {})
    evaluation = version.get("evaluation")
    report("8. v2 now carries its evaluation", status == 200 and evaluation is not None, f"HTTP {status}")
    if evaluation:
        _report_evaluation(evaluation)

    status, _ = call("POST", f"/agents/{AGENT}/promote", {"version": 2})
    report("11. promoting is still allowed, whatever the score", status == 200, f"HTTP {status}")
    status, detail = call("GET", f"/agents/{AGENT}")
    version = next((v for v in detail.get("versions", []) if v["version"] == 2), {})
    stale = (version.get("evaluation") or {}).get("out_of_date", [])
    report("12. after promotion the score says it was compared with a version that is no longer live", any("is live now" in line for line in stale), "; ".join(stale) or "(none reported)")
    return finish()


if __name__ == "__main__":
    sys.exit(main())
