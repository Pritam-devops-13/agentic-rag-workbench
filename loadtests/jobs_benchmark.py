#!/usr/bin/env python
"""Before and after: what moving slow work into background jobs changes, measured.

Runs against the disposable stack (see docs/async_jobs.md: PostgreSQL, RabbitMQ and MLflow on loopback ports, in
their own Compose project), never your real stack:

    docker compose -p ai-lab-it -f tests/integration/jobs_stack/docker-compose.yml up -d --wait
    python loadtests/jobs_benchmark.py            # all four, a few minutes
    python loadtests/jobs_benchmark.py --quick    # fewer repetitions, a minute or two
    python loadtests/jobs_benchmark.py --only lanes

The relay and the workers run as separate OS processes (as the containers do), so parallelism is real. The API is
the real FastAPI application driven in-process, with the principal supplied (no login, no gateway). The model is
a deterministic stand-in with a fixed delay; document embedding is the project's own ``HashingEmbedder``.

What the numbers are, and are not: they compare the synchronous path with the job path *on this machine, with
these stand-ins*. They show where time goes and what the job path buys; they are not capacity figures for a
production deployment with a real model, a real network and a real embedding model.

Four experiments:

1. ``latency``     how long the upload request takes, in the request versus as a job, and how long until indexed.
2. ``throughput``  documents per second as worker processes and slots are added.
3. ``lanes``       a small upload's wait while large ones are queued ahead, with and without separate lanes.
4. ``judge``       an evaluation as one blocking request versus as a job, including what a failure costs.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import importlib.util
import io
import json
import logging
import os
import signal
import statistics
import subprocess
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT), str(ROOT / "tests" / "integration")]

import httpx  # noqa: E402
import psycopg  # noqa: E402

PG = "postgresql://it:it-only-password@127.0.0.1:25433/it"
MANAGEMENT = "http://127.0.0.1:25673/api"
MLFLOW = "http://127.0.0.1:25000"
QUEUES = ("q.ingest.fast", "q.ingest.bulk", "q.eval.judge", "q.dead")
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# ── the environment ──────────────────────────────────────────────────────────


class Environment:
    """A fresh database, a clean broker, and the application's settings pointed at them."""

    def __init__(self) -> None:
        self.name = f"bench_{uuid.uuid4().hex[:10]}"
        self.admin = psycopg.connect(PG, autocommit=True, connect_timeout=3)
        self.admin.execute(f'CREATE DATABASE "{self.name}"')
        self.env = {
            "POSTGRES_HOST": "127.0.0.1",
            "POSTGRES_PORT": "25433",
            "POSTGRES_DB": self.name,
            "POSTGRES_USER": "it",
            "POSTGRES_PASSWORD": "it-only-password",
            "MLFLOW_TRACKING_URI": MLFLOW,
            "MLFLOW_ENABLE_ASYNC_TRACE_LOGGING": "false",
            "AUTH_ENABLED": "false",
            "RABBITMQ_HOST": "127.0.0.1",
            "RABBITMQ_PORT": "25672",
            "RABBITMQ_VHOST": "/",
            "RABBITMQ_USER": "it",
            "RABBITMQ_PASSWORD": "it-only-password",
            "METRICS_PORT": "0",
            "PYTHONPATH": f"{ROOT / 'src'}{os.pathsep}{ROOT}",
        }
        os.environ.update(self.env)
        from ai_engineer_lab.core.config import get_settings

        get_settings.cache_clear()
        from ai_engineer_lab.jobs.migrations import apply_migrations
        from ai_engineer_lab.jobs.repository import ConnectingDatabase, JobRepository

        self.dsn = get_settings().postgres_tracking_uri
        apply_migrations(self.dsn)
        self.repo = JobRepository(ConnectingDatabase(self.dsn))
        self.processes: list[subprocess.Popen] = []

    def wipe_broker(self) -> None:
        auth = ("it", "it-only-password")
        for queue in QUEUES:
            httpx.delete(f"{MANAGEMENT}/queues/%2F/{queue}", auth=auth, timeout=10)
        for exchange in ("jobs", "jobs.dlx"):
            httpx.delete(f"{MANAGEMENT}/exchanges/%2F/{exchange}", auth=auth, timeout=10)

    def reset(self) -> None:
        """Between experiments: no processes, an empty broker and empty job tables."""
        self.stop_processes()
        self.wipe_broker()
        with self.repo.database.connection() as conn:
            conn.execute(
                "TRUNCATE async_jobs, async_job_blobs, async_job_events, async_outbox, async_dead_letters CASCADE"
            )

    def spawn(
        self, module: str, *args: str, extra_env: dict[str, str] | None = None
    ) -> subprocess.Popen:
        # JOBS_BENCH_LOGS=<dir> keeps what the relay and workers say, for diagnosing a failed run.
        log_dir = os.environ.get("JOBS_BENCH_LOGS")
        stderr: int | io.TextIOWrapper = subprocess.DEVNULL
        if log_dir:
            name = f"{module.rsplit('.', 1)[-1]}-{len(self.processes)}.log"
            stderr = open(Path(log_dir) / name, "w")  # noqa: SIM115 - the child keeps it; closed at exit
        process = subprocess.Popen(
            [sys.executable, "-m", module, *args],
            env={**os.environ, **self.env, **(extra_env or {})},
            cwd=ROOT,
            stdout=subprocess.DEVNULL,
            stderr=stderr,
        )
        self.processes.append(process)
        return process

    def start_relay(self) -> None:
        self.spawn("ai_engineer_lab.messaging.relay", extra_env={"JOBS_LEASE_SECONDS": "10"})
        time.sleep(3)  # connects, declares the topology

    def start_workers(self, queues: str, *, processes: int, slots: int) -> None:
        for n in range(processes):
            self.spawn(
                "ai_engineer_lab.messaging.worker",
                "--queues", queues, "--concurrency", str(slots), "--name", f"bench-{queues}-{n}", "--poll-max", "0.2",
            )  # fmt: skip
        time.sleep(3 + processes)  # imports, connects

    def stop_processes(self) -> None:
        for process in self.processes:
            if process.poll() is None:
                process.send_signal(signal.SIGTERM)
        for process in self.processes:
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
        self.processes.clear()

    def close(self) -> None:
        self.stop_processes()
        self.wipe_broker()
        self.admin.execute(f'DROP DATABASE IF EXISTS "{self.name}" WITH (FORCE)')


# ── an API to drive ──────────────────────────────────────────────────────────


class Client:
    def __init__(self, env: Environment, **settings_overrides) -> None:
        from fastapi.testclient import TestClient

        support = load("job_api_support", ROOT / "tests" / "integration" / "job_api_support.py")
        from ai_engineer_lab.core.config import Settings

        # The per-organization limit on unfinished jobs (20) is real, and it is what stopped the first attempt at
        # this benchmark; raise it here, since the point is to measure throughput, not to hit the limit.
        settings_overrides.setdefault("jobs_max_active_per_tenant", 10_000)
        settings = Settings(
            _env_file=None, jobs_enabled=True, auth_enabled=False, **settings_overrides
        )
        self.api = support.Api(SimpleNamespace(settings=settings, repo=env.repo))
        self.user = support.MEMBER
        self.http = TestClient(self.api.app)
        import ai_engineer_lab.api.middleware as middleware
        import ai_engineer_lab.authentication.middleware as auth_middleware

        def off():
            return SimpleNamespace(auth_enabled=False, environment="local", api_instance_name=None)

        middleware.get_settings = off
        auth_middleware.get_settings = off

    def as_(self, user) -> Client:
        self.api.current = user
        self.user = user
        return self

    def upload(self, content: bytes, name: str, *, asynchronous: bool, tenant: str):
        from ai_engineer_lab.authz import AuthenticatedUser

        self.as_(AuthenticatedUser(user_id="dev-user", tenant_id=tenant, role="member"))
        headers = {"Prefer": "respond-async"} if asynchronous else {}
        started = time.perf_counter()
        response = self.http.post(
            "/rag/documents", files={"file": (name, content, DOCX)}, headers=headers
        )
        elapsed = time.perf_counter() - started
        assert response.status_code in (201, 202), response.text
        return response, elapsed

    def close(self) -> None:
        self.api.close()


def docx_bytes(paragraphs: list[str]) -> bytes:
    import docx

    document = docx.Document()
    for paragraph in paragraphs:
        document.add_paragraph(paragraph)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def small_document(n: int) -> bytes:
    return docx_bytes(
        [f"Report {n}: revenue grew {n}% in the quarter.", "Costs were flat.", f"Headcount {n}."]
    )


def large_document(n: int, chars: int = 1_650_000) -> bytes:
    """Incompressible text, so that the file is about 1.2 MiB: over the fast-lane limit."""
    words = [base64.b64encode(os.urandom(300)).decode() for _ in range(chars // 400)]
    return docx_bytes([f"Large {n} part {i}: {w}" for i, w in enumerate(words)])


def percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))]


def summarize(values: list[float]) -> dict[str, float]:
    return {
        "n": len(values),
        "mean": round(statistics.fmean(values), 3),
        "p50": round(percentile(values, 0.5), 3),
        "p95": round(percentile(values, 0.95), 3),
        "max": round(max(values), 3),
    }


def wait_done(env: Environment, job_ids: list[str], *, timeout: float = 600) -> dict[str, object]:
    """Poll until every job is terminal; returns {job_id: finished_at}."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        jobs = {i: env.repo.get_job(i) for i in job_ids}
        if all(j.state.value in {"COMPLETED", "FAILED", "CANCELLED"} for j in jobs.values()):
            bad = [i for i, j in jobs.items() if j.state.value != "COMPLETED"]
            assert not bad, (
                f"{len(bad)} job(s) did not complete: {[jobs[b].error for b in bad[:2]]}"
            )
            return {i: j.finished_at for i, j in jobs.items()}
        time.sleep(0.2)
    raise TimeoutError("jobs did not finish")


# ── 1. latency ───────────────────────────────────────────────────────────────


def latency(env: Environment, quick: bool) -> dict:
    n = 6 if quick else 15
    results: dict = {}
    for label, make in (("small (~36 KB)", small_document), ("large (~1.2 MB)", large_document)):
        env.reset()
        env.start_relay()
        env.start_workers("q.ingest.fast,q.ingest.bulk", processes=2, slots=2)
        client = Client(env)
        count = n if "small" in label else max(3, n // 3)
        sync_times, async_times, e2e = [], [], []
        for i in range(count):
            _, elapsed = client.upload(
                make(1000 + i), f"s{i}.docx", asynchronous=False, tenant="org_benchsync"
            )
            sync_times.append(elapsed)
        for i in range(count):
            t0 = time.perf_counter()
            response, elapsed = client.upload(
                make(2000 + i), f"a{i}.docx", asynchronous=True, tenant="org_benchasync"
            )
            async_times.append(elapsed)
            job_id = response.json()["job_id"]
            wait_done(env, [job_id], timeout=300)
            e2e.append(time.perf_counter() - t0)
        client.close()
        results[label] = {
            "in the request (before): the user waits": summarize(sync_times),
            "as a job (after): the request returns": summarize(async_times),
            "as a job (after): until it is indexed": summarize(e2e),
        }
    return results


# ── 2. throughput ────────────────────────────────────────────────────────────


def throughput(env: Environment, quick: bool) -> dict:
    """How fast the workers drain a backlog, with the jobs created straight in the database so that the (sequential,
    in-process) upload API is not the limit. What the API costs per upload is measured by ``latency``."""
    import hashlib

    documents = 40 if quick else 120
    configurations = [(1, 1), (1, 4), (2, 4), (4, 4)] if not quick else [(1, 1), (2, 4)]
    contents = [small_document(i) for i in range(documents)]
    results = {}
    for processes, slots in configurations:
        env.reset()
        env.start_relay()
        env.start_workers("q.ingest.fast", processes=processes, slots=slots)
        started = time.perf_counter()
        ids = []
        for i, content in enumerate(contents):
            sha = hashlib.sha256(content).hexdigest()
            created = env.repo.create_job(
                tenant_id="org_benchtput",
                job_type="ingest.document",
                lane="ingest.fast",
                created_by="dev-user",
                payload={"title": f"t{i}.docx", "filename": f"t{i}.docx", "content_sha256": sha, "size_bytes": len(content)},
                idempotency_key=f"bench-{i}",
                blob=content,
                blob_sha256=sha,
            )  # fmt: skip
            ids.append(created.job.job_id)
        queued = time.perf_counter() - started
        wait_done(env, ids)
        total = time.perf_counter() - started
        results[f"{processes} worker process(es) x {slots} slot(s)"] = {
            "documents": documents,
            "all queued after (s)": round(queued, 2),
            "all indexed after (s)": round(total, 2),
            "documents per second": round(documents / total, 2),
        }
    return results


# ── 3. lanes ─────────────────────────────────────────────────────────────────


def lanes(env: Environment, quick: bool) -> dict:
    larges, smalls = (4, 8) if quick else (8, 20)
    results = {}
    big = [large_document(i) for i in range(larges)]
    small = [small_document(i) for i in range(smalls)]
    for label, fast_limit, workers in (
        (
            "one shared lane (before): 6 slots serve everything in arrival order",
            10**9,
            [("q.ingest.fast", 1, 6)],
        ),
        (
            "separate lanes (after): 3 slots for small files, 3 for large",
            1_048_576,
            [("q.ingest.fast", 1, 3), ("q.ingest.bulk", 1, 3)],
        ),
    ):
        env.reset()
        env.start_relay()
        for queues, processes, slots in workers:
            env.start_workers(queues, processes=processes, slots=slots)
        client = Client(env, jobs_fast_lane_max_bytes=fast_limit)
        sent: dict[str, float] = {}
        small_ids: list[str] = []
        for i, content in enumerate(big):  # the large ones arrive first and fill the workers
            client.upload(content, f"big{i}.docx", asynchronous=True, tenant="org_benchlanes")
        time.sleep(0.5)
        for i, content in enumerate(small):
            started = time.perf_counter()
            response, _ = client.upload(
                content, f"small{i}.docx", asynchronous=True, tenant="org_benchlanes"
            )
            job_id = response.json()["job_id"]
            sent[job_id] = started
            small_ids.append(job_id)
        finished = wait_done(env, small_ids, timeout=900)
        waits = [(finished[i] - env.repo.get_job(i).created_at).total_seconds() for i in small_ids]
        client.close()
        results[label] = {"small file: from upload to indexed (s)": summarize(waits)}
    return results


# ── 4. the evaluation ────────────────────────────────────────────────────────


class Model:
    """A deterministic judge with a fixed delay; fails once at ``fail_at`` if set. Counts every request."""

    def __init__(self, delay: float, fail_at: int | None = None) -> None:
        self.delay, self.fail_at, self.calls = delay, fail_at, 0

    def __call__(self, question, response, reference=None):
        import ai_engineer_lab.evaluation.judge as judge

        self.calls += 1
        time.sleep(self.delay)
        if self.fail_at is not None and self.calls == self.fail_at:
            raise ConnectionError("the model gateway went away")
        return judge.JudgeVerdict(score=0.8, label="pass", rationale="graded")


def judge_experiment(env: Environment, quick: bool) -> dict:
    import ai_engineer_lab.evaluation.judge as judge_module
    import mlflow
    from mlflow.entities import SpanType
    from mlflow.entities.trace_location import MlflowExperimentLocation

    from ai_engineer_lab.authz.principal import DEV_USER
    from ai_engineer_lab.core.config import get_settings
    from ai_engineer_lab.tracking.experiments import EXPERIMENT_CHAT, org_experiment

    samples, delay, fail_at = (10, 0.2, 6) if quick else (20, 0.3, 12)
    # The chats to judge are recorded in the default workspace: both paths read the development organization's.
    with org_experiment(get_settings(), None, EXPERIMENT_CHAT) as (_, experiment_id):
        for i in range(samples):
            with mlflow.start_span(
                name="chat", span_type=SpanType.CHAIN,
                trace_destination=MlflowExperimentLocation(experiment_id=experiment_id),
            ) as span:  # fmt: skip
                span.set_inputs({"question": f"bench-{uuid.uuid4().hex[:8]} question {i}"})
                span.set_outputs("an answer")
        mlflow.flush_trace_async_logging()

    client = Client(env)
    client.as_(DEV_USER)
    results: dict = {}

    # before: one blocking request. A failure costs the whole request, and a retry starts from the beginning.
    env.reset()
    model = Model(delay, fail_at=fail_at)
    judge_module.judge_response = model
    started = time.perf_counter()
    failed = False
    try:
        client.http.post(
            "/eval/judge", json={"run_id": f"sync-{uuid.uuid4().hex[:6]}", "max_results": samples}
        )
    except Exception:
        failed = True
    first_attempt = time.perf_counter() - started
    run_id = f"sync-{uuid.uuid4().hex[:6]}"
    started = time.perf_counter()
    response = client.http.post("/eval/judge", json={"run_id": run_id, "max_results": samples})
    retry = time.perf_counter() - started
    results["before: one blocking request"] = {
        "model requests to get one finished run": model.calls,
        "first attempt (failed part-way) kept the caller waiting (s)": round(first_attempt, 1),
        "the retry started again from the first chat (s)": round(retry, 1),
        "first attempt raised to the caller": failed or response.status_code != 200,
        "request finished with": response.status_code,
    }

    # after: a job. The request returns at once; the failure retries by itself and resumes where it stopped.
    env.reset()
    env.start_relay()
    model = Model(delay, fail_at=fail_at)
    judge_module.judge_response = model
    stop = start_judge_worker_in_process(env)  # in this process, so that it uses the stand-in model
    time.sleep(3)
    client.as_(DEV_USER)
    run_id = f"job-{uuid.uuid4().hex[:6]}"
    started = time.perf_counter()
    created = client.http.post(
        "/jobs", json={"type": "eval.judge", "params": {"run_id": run_id, "max_results": samples}}
    )
    accepted = time.perf_counter() - started
    assert created.status_code == 202, created.text
    job_id = created.json()["job_id"]
    wait_done(env, [job_id], timeout=300)
    total = time.perf_counter() - started
    done = env.repo.get_job(job_id)
    stop()
    results["after: a background job"] = {
        "model requests to get one finished run": model.calls,
        "the request returned after (s)": round(accepted, 3),
        "the failure was retried by itself: attempts": done.attempt,
        "chats it did not have to judge again after the failure": (done.result or {}).get(
            "resumed_from"
        ),
        "run finished after (s), including the retry delay": round(total, 1),
    }
    client.close()
    return results


def start_judge_worker_in_process(env: Environment):
    """One evaluation worker on a thread of its own, returning a function that stops it."""
    import asyncio
    import threading

    from ai_engineer_lab.core.config import get_settings
    from ai_engineer_lab.messaging.worker import Worker

    worker = Worker(
        get_settings(), env.repo, queues=["q.eval.judge"], concurrency=1,
        name="bench-judge", poll_max=0.2, shutdown_grace=5.0,
    )  # fmt: skip
    loop_holder: dict = {}

    def run() -> None:
        loop = asyncio.new_event_loop()
        loop_holder["loop"] = loop
        loop.run_until_complete(worker.run())

    thread = threading.Thread(target=run, daemon=True, name="bench-judge")
    thread.start()

    def stop() -> None:
        loop = loop_holder.get("loop")
        if loop is not None:
            loop.call_soon_threadsafe(worker.stop)
        thread.join(timeout=15)

    return stop


EXPERIMENTS = {
    "latency": latency,
    "throughput": throughput,
    "lanes": lanes,
    "judge": judge_experiment,
}


def render(results: dict) -> str:
    lines: list[str] = []
    for experiment, body in results.items():
        lines.append(f"\n### {experiment}\n")

        def walk(node, indent=0):
            for key, value in node.items():
                if isinstance(value, dict) and not {"n", "p50"} <= set(value):
                    lines.append(f"{'  ' * indent}- **{key}**")
                    walk(value, indent + 1)
                elif isinstance(value, dict):
                    lines.append(
                        f"{'  ' * indent}- {key}: p50 {value['p50']} s, p95 {value['p95']} s, mean {value['mean']} s, max {value['max']} s (n={value['n']})"
                    )
                else:
                    lines.append(f"{'  ' * indent}- {key}: {value}")

        walk(body)
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--quick", action="store_true")
    parser.add_argument("--only", choices=sorted(EXPERIMENTS), action="append")
    parser.add_argument("--out", default=str(ROOT / "reports" / "jobs_benchmark.json"))
    args = parser.parse_args()

    try:
        httpx.get(f"{MLFLOW}/health", timeout=3).raise_for_status()
        httpx.get(
            f"{MANAGEMENT}/overview", auth=("it", "it-only-password"), timeout=3
        ).raise_for_status()
    except Exception as exc:
        print(
            f"The disposable stack is not running ({type(exc).__name__}). Start it first; see the docstring."
        )
        return 2

    logging.disable(logging.INFO)  # one request log line per upload would bury the results
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    env = Environment()
    results: dict = {}
    try:
        for name in args.only or list(EXPERIMENTS):
            print(f"running {name} ...", file=sys.stderr, flush=True)
            started = time.perf_counter()
            with contextlib.redirect_stdout(
                io.StringIO()
            ):  # MLflow prints a "View run" line per run
                results[name] = EXPERIMENTS[name](env, args.quick)
            out.write_text(
                json.dumps(results, indent=2)
            )  # keep what finished even if a later one fails
            print(f"  done in {time.perf_counter() - started:.0f}s", file=sys.stderr, flush=True)
    finally:
        env.close()
    print(render(results))
    print(f"\nwritten to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
