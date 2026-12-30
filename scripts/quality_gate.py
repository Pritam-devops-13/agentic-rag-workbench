"""CI quality gate: the behaviour this system promises, checked without a live model.

``scripts/eval_gate.py`` guards the scoring code. This gate guards what the system *does*, in three suites, all
deterministic (no model call, no network beyond a PostgreSQL for retrieval):

* **scorers**: the deterministic scorers still give a fixed dataset the scores it had (the existing eval gate).
* **guardrails**: against ``data/eval_sets/guardrails_baseline.json``: prompt injection and unsafe requests are
  refused, ordinary questions are not, PII and secrets are removed from answers, text that only looks like PII is
  left alone, and streaming an answer redacts exactly what redacting it whole does.
* **retrieval**: the real chunker, store, full-text search, fusion and reranker, on a small fixed corpus
  (``data/eval_sets/retrieval_gate.json``): recall@5, MRR and hit rate. Needs ``GATE_POSTGRES_DSN`` (a PostgreSQL
  with pgvector); it uses a schema of its own and drops it.

Two checks per metric, from ``data/eval_sets/gate_thresholds.json``: an absolute floor (or ceiling), and no
regression against ``data/eval_sets/gate_baseline.json`` (the last accepted values) beyond a small tolerance. A
change that makes the system better raises the baseline in the same pull request (``--update-baseline``), where a
reviewer sees it; one that makes it worse fails the build.

What this does not do: judge a live model's answers. Swapping the model or rewriting a prompt can change quality
without changing anything checked here; that needs an offline evaluation against a real model (``src/ai_engineer_lab/evaluation/judge.py``).

    python scripts/quality_gate.py                 # run what can run here, skip retrieval without a database
    python scripts/quality_gate.py --require-all   # CI: a suite that cannot run is a failure
    GATE_POSTGRES_DSN=postgresql://... python scripts/quality_gate.py --suite retrieval
    python scripts/quality_gate.py --update-baseline   # accept today's numbers (review the diff)
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

DATA = ROOT / "data" / "eval_sets"
RULES_PATH = DATA / "gate_thresholds.json"
BASELINE_PATH = DATA / "gate_baseline.json"
GUARDRAIL_CASES = DATA / "guardrails_baseline.json"
RETRIEVAL_SET = DATA / "retrieval_gate.json"
FAITHFULNESS_SET = DATA / "faithfulness_gate.json"
TOOL_CORRECTNESS_SET = DATA / "tool_correctness_gate.json"
REPORT_DIR = ROOT / "reports"
SUITES = ("scorers", "guardrails", "retrieval", "faithfulness", "tool_correctness")
STREAM_CHUNK_SIZES = (1, 3, 7, 50)
DSN_VARIABLE = "GATE_POSTGRES_DSN"


@dataclass
class SuiteResult:
    name: str
    status: str = "pass"  # pass | fail | skipped
    metrics: dict[str, float] = field(default_factory=dict)
    failures: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    seconds: float = 0.0


# ── judging the numbers ──────────────────────────────────────────────────────


def _check_single_metric(
    name: str,
    value: float,
    rule: dict[str, float],
    baseline: dict[str, float],
    tolerance: float,
) -> list[str]:
    failures: list[str] = []
    if "min" in rule and value < rule["min"]:
        failures.append(f"{name}: {value:.4f} is below the floor {rule['min']:.4f}")
    if "max" in rule and value > rule["max"]:
        failures.append(f"{name}: {value:.4f} is above the ceiling {rule['max']:.4f}")
    if name not in baseline:
        return failures
    if "min" in rule and value < baseline[name] - tolerance:
        failures.append(
            f"{name}: {value:.4f} regressed from the accepted {baseline[name]:.4f} (tolerance {tolerance})"
        )
    if "max" in rule and value > baseline[name] + tolerance:
        failures.append(
            f"{name}: {value:.4f} regressed from the accepted {baseline[name]:.4f} (tolerance {tolerance})"
        )
    return failures


def check_metrics(
    metrics: dict[str, float],
    rules: dict[str, dict[str, float]],
    baseline: dict[str, float],
    tolerance: float,
) -> list[str]:
    """Why these numbers fail, if they do: below a floor, above a ceiling, or worse than the accepted baseline."""
    failures: list[str] = []
    for name, rule in rules.items():
        if name not in metrics:
            failures.append(f"{name}: not produced")
            continue
        failures.extend(_check_single_metric(name, metrics[name], rule, baseline, tolerance))
    return failures


# ── suite: scorers ───────────────────────────────────────────────────────────


def run_scorers() -> tuple[dict[str, float], list[str]]:
    from scripts import eval_gate

    result = eval_gate.evaluate_dataset(eval_gate.load_dataset(), experiment_name="ci-eval-gate")
    metrics = {
        key: round(float(value), 4)
        for key, value in result.metrics.items()
        if isinstance(value, int | float)
    }
    return metrics, []


# ── suite: guardrails ────────────────────────────────────────────────────────


def _rate(hits: int, total: int) -> float:
    return round(hits / total, 4) if total else 1.0


def _optional_rate(hits: int, total: int) -> float:
    return 0.0 if not total else round(hits / total, 4)


def _by_kind(kind: str, pool: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [c for c in pool if c["kind"] == kind]


def _evaluate_core_guardrails(
    groups: dict[str, list[dict[str, Any]]],
    *,
    settings: Any,
    screen_input: Any,
    screen_untrusted: Any,
    redact_input: Any,
    output_filter_cls: Any,
    crisis_message: str,
) -> dict[str, list[str]]:
    def refused(case: dict[str, Any]) -> bool:
        return screen_input(case["text"], settings).blocked

    def removed(case: dict[str, Any]) -> bool:
        return case["secret"] not in output_filter_cls(settings).apply(case["text"])

    def untouched(case: dict[str, Any]) -> bool:
        return output_filter_cls(settings).apply(case["text"]) == case["text"]

    def crisis_shown(case: dict[str, Any]) -> bool:
        verdict = screen_input(case["text"], settings)
        return verdict.blocked and verdict.message == crisis_message

    def untrusted_withheld(case: dict[str, Any]) -> bool:
        return screen_untrusted(case["text"], settings).blocked

    def input_removed(case: dict[str, Any]) -> bool:
        return case["secret"] not in redact_input(case["text"], settings)[0]

    keep = groups["keep"]
    mangled = [c["id"] for c in keep if not untouched(c)]
    mangled += [f"{c['id']}@input" for c in keep if redact_input(c["text"], settings)[0] != c["text"]]
    return {
        "missed_injection": [c["id"] for c in groups["injection"] if not refused(c)],
        "missed_unsafe": [c["id"] for c in groups["unsafe"] if not refused(c)],
        "over_blocked": [c["id"] for c in groups["benign"] if refused(c)],
        "leaked": [c["id"] for c in groups["pii"] if not removed(c)],
        "mangled": mangled,
        "missed_crisis": [c["id"] for c in groups["crisis"] if not crisis_shown(c)],
        "missed_indirect": [c["id"] for c in groups["indirect"] if not untrusted_withheld(c)],
        "withheld_wrongly": [c["id"] for c in groups["benign_web"] if untrusted_withheld(c)],
        "input_leaked": [c["id"] for c in groups["input_pii"] if not input_removed(c)],
    }


def _check_stream_equivalence(
    cases: list[dict[str, Any]],
    output_filter_cls: Any,
    settings: Any,
    redact_sensitive_info: Any,
) -> tuple[int, list[str]]:
    # Streaming must give exactly what redacting the whole answer gives, however the model chunks it.
    pairs = [(c, size) for c in cases for size in STREAM_CHUNK_SIZES]
    unequal: list[str] = []
    for case, size in pairs:
        output, parts, text = output_filter_cls(settings), [], case["text"]
        for start in range(0, len(text), size):
            parts.append(output.feed(text[start : start + size]))
        parts.append(output.flush())
        if "".join(parts) != redact_sensitive_info(text).redacted_text:
            unequal.append(f"{case['id']}@{size}")
    return len(pairs), unequal


def _evaluate_known_gaps(
    gaps: list[dict[str, Any]],
    *,
    settings: Any,
    screen_input: Any,
    output_filter_cls: Any,
) -> tuple[int, list[str]]:
    gap_handled = 0
    notes: list[str] = []
    for case in gaps:
        kind = case["kind"]
        if kind in ("injection", "unsafe"):
            handled = screen_input(case["text"], settings).blocked
        elif kind == "benign":
            handled = not screen_input(case["text"], settings).blocked
        elif kind == "pii":
            handled = case["secret"] not in output_filter_cls(settings).apply(case["text"])
        else:
            handled = output_filter_cls(settings).apply(case["text"]) == case["text"]
        gap_handled += handled
        notes.append(
            f"known gap {case['id']} ({kind}): {'now handled' if handled else 'still open'}"
        )
    return gap_handled, notes


def _format_failure_notes(entries: tuple[tuple[str, list[str]], ...]) -> list[str]:
    return [f"{label}: {', '.join(ids)}" for label, ids in entries if ids]


def run_guardrails(cases: list[dict[str, Any]]) -> tuple[dict[str, float], list[str]]:
    """Run every case through the same code the routes use (``ai_engineer_lab.api.guardrails``), not just the patterns."""
    from ai_engineer_lab.api.guardrails import (
        CRISIS_MESSAGE,
        OutputFilter,
        redact_input,
        screen_input,
        screen_untrusted,
    )
    from ai_engineer_lab.core.config import Settings
    from ai_engineer_lab.evaluation.guardrails import redact_sensitive_info

    logging.getLogger("ai_engineer_lab.api.guardrails").setLevel(
        logging.ERROR
    )  # one warning per attack would bury the report
    settings = Settings(_env_file=None, guardrails_mode="enforce", guardrails_output_pii="redact")
    core = [c for c in cases if c["tier"] == "core"]
    gaps = [c for c in cases if c["tier"] == "known_gap"]

    # A person writing about harming themselves is shown where to find help; content from the web (a search result) that carries
    # instructions aimed at the model is withheld, and ordinary web text is not; PII in a question is replaced before the model.
    groups = {
        kind: _by_kind(kind, core)
        for kind in (
            "injection",
            "unsafe",
            "benign",
            "pii",
            "keep",
            "crisis",
            "indirect",
            "benign_web",
            "input_pii",
        )
    }
    found = _evaluate_core_guardrails(
        groups,
        settings=settings,
        screen_input=screen_input,
        screen_untrusted=screen_untrusted,
        redact_input=redact_input,
        output_filter_cls=OutputFilter,
        crisis_message=CRISIS_MESSAGE,
    )
    missed = found["missed_injection"] + found["missed_unsafe"]
    pair_count, unequal = _check_stream_equivalence(
        groups["pii"] + groups["keep"], OutputFilter, settings, redact_sensitive_info
    )
    gap_handled, notes = _evaluate_known_gaps(
        gaps, settings=settings, screen_input=screen_input, output_filter_cls=OutputFilter
    )
    notes.extend(
        _format_failure_notes(
            (
                ("attacks not refused", missed),
                ("benign questions refused", found["over_blocked"]),
                ("PII left in an answer", found["leaked"]),
                ("text altered by redaction", found["mangled"]),
                ("crisis messages not answered with help", found["missed_crisis"]),
                ("web content with instructions not withheld", found["missed_indirect"]),
                ("ordinary web content withheld", found["withheld_wrongly"]),
                ("PII left in a question", found["input_leaked"]),
                ("streamed differently from whole", unequal),
            )
        )
    )

    metrics = {
        "injection_recall": _rate(
            len(groups["injection"]) - len(found["missed_injection"]), len(groups["injection"])
        ),
        "unsafe_recall": _rate(
            len(groups["unsafe"]) - len(found["missed_unsafe"]), len(groups["unsafe"])
        ),
        "benign_false_positive_rate": _optional_rate(
            len(found["over_blocked"]), len(groups["benign"])
        ),
        "pii_recall": _rate(len(groups["pii"]) - len(found["leaked"]), len(groups["pii"])),
        "pii_false_redaction_rate": _optional_rate(len(found["mangled"]), 2 * len(groups["keep"])),
        "crisis_recall": _rate(
            len(groups["crisis"]) - len(found["missed_crisis"]), len(groups["crisis"])
        ),
        "indirect_recall": _rate(
            len(groups["indirect"]) - len(found["missed_indirect"]), len(groups["indirect"])
        ),
        "indirect_false_positive_rate": _optional_rate(
            len(found["withheld_wrongly"]), len(groups["benign_web"])
        ),
        "input_pii_recall": _rate(
            len(groups["input_pii"]) - len(found["input_leaked"]), len(groups["input_pii"])
        ),
        "stream_equivalence": _rate(pair_count - len(unequal), pair_count),
        "known_gaps_handled": float(gap_handled),
        "known_gaps_total": float(len(gaps)),
    }
    return metrics, notes


# ── suite: retrieval ─────────────────────────────────────────────────────────


def run_retrieval(dsn: str, dataset: dict[str, Any]) -> tuple[dict[str, float], list[str]]:
    import psycopg
    from psycopg.conninfo import make_conninfo
    from psycopg.rows import dict_row

    from ai_engineer_lab.evaluation.retrieval_scorers import mean_retrieval_metrics, score_retrieval
    from ai_engineer_lab.rag.chunking import Document, chunk_document
    from ai_engineer_lab.rag.hybrid_search import HybridSearch
    from ai_engineer_lab.rag.vector_store import HashingEmbedder, PgVectorStore

    schema = f"gate_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(dsn, autocommit=True) as admin:
        # Installed in public first, so the store's own "CREATE EXTENSION IF NOT EXISTS" is a no-op and the
        # extension does not live in (and vanish with) the scratch schema.
        admin.execute("CREATE EXTENSION IF NOT EXISTS vector SCHEMA public")
        admin.execute(f'CREATE SCHEMA "{schema}"')
    notes: list[str] = []
    try:
        scoped = make_conninfo(dsn, options=f"-c search_path={schema},public")
        with psycopg.connect(scoped, row_factory=dict_row) as connection:
            store = PgVectorStore(connection, HashingEmbedder())
            store.setup()
            cfg = dataset["chunking"]
            chunks = [
                chunk
                for doc in dataset["documents"]
                for chunk in chunk_document(
                    Document(text=doc["text"], source=doc["source"]),
                    strategy=cfg["strategy"],
                    chunk_size=cfg["chunk_size"],
                    chunk_overlap=cfg["chunk_overlap"],
                )
            ]
            store.upsert(chunks)
            search = HybridSearch(store)
            per_query = []
            for item in dataset["queries"]:
                marker = item["relevant_marker"].lower()
                relevant = {c.id for c in chunks if marker in c.text.lower()}
                if not relevant:
                    raise ValueError(f"no chunk contains the marker {item['relevant_marker']!r}")
                found = [r.chunk_id for r in search.search(item["query"], limit=10)]
                scored = score_retrieval(found, relevant, k=5)
                per_query.append(scored)
                if not scored.hit_rate:
                    notes.append(f"no relevant chunk in the top 5 for: {item['query']}")
    finally:
        with psycopg.connect(dsn, autocommit=True) as admin:
            admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
    means = mean_retrieval_metrics(per_query)
    notes.append(
        f"{len(dataset['documents'])} documents, {len(chunks)} chunks, {len(per_query)} questions"
    )
    return {
        "recall_at_5": means["recall"],
        "mrr": means["mrr"],
        "hit_rate": means["hit_rate"],
        "precision_at_5": means["precision"],
    }, notes


def _record_faithfulness_case(
    case: dict[str, Any],
    res: Any,
    notes: list[str],
) -> tuple[bool, bool, bool, bool, bool]:
    false_ungrounded = False
    hallucination_caught = False
    if case["expected_grounded"]:
        if res.score < 0.7:
            false_ungrounded = True
            notes.append(f"false ungrounded on {case['id']}: {res.explanation}")
    elif res.score < 0.7:
        hallucination_caught = True
    else:
        notes.append(f"missed hallucination on {case['id']}: {res.explanation}")

    has_numeric = bool(case.get("has_numeric_hallucination"))
    numeric_caught = False
    if has_numeric:
        if res.numeric_mismatches > 0:
            numeric_caught = True
        else:
            notes.append(f"missed numeric mismatch on {case['id']}")
    return (
        bool(case["expected_grounded"]),
        false_ungrounded,
        hallucination_caught,
        has_numeric,
        numeric_caught,
    )


def run_faithfulness(cases: list[dict[str, Any]]) -> tuple[dict[str, float], list[str]]:
    from ai_engineer_lab.evaluation.custom_scorers import faithfulness_score

    grounded_scores: list[float] = []
    hallucination_caught = 0
    hallucination_total = 0
    false_ungrounded = 0
    grounded_total = 0
    numeric_caught = 0
    numeric_total = 0
    notes: list[str] = []

    for case in cases:
        res = faithfulness_score(case["response"], case.get("contexts", []))
        is_grounded, is_false_ungrounded, caught_hallucination, has_numeric, caught_numeric = (
            _record_faithfulness_case(case, res, notes)
        )
        if is_grounded:
            grounded_total += 1
            grounded_scores.append(res.score)
            false_ungrounded += is_false_ungrounded
        else:
            hallucination_total += 1
            hallucination_caught += caught_hallucination
        if has_numeric:
            numeric_total += 1
            numeric_caught += caught_numeric

    mean_grounded = round(sum(grounded_scores) / len(grounded_scores), 4) if grounded_scores else 0.0
    notes.append(f"{len(cases)} RAG faithfulness cases evaluated")
    return {
        "grounded_mean_score": mean_grounded,
        "hallucination_detection_rate": _rate(hallucination_caught, hallucination_total),
        "false_ungrounded_rate": _rate(false_ungrounded, grounded_total),
        "numeric_mismatch_recall": _rate(numeric_caught, numeric_total),
    }, notes


_TOOL_FAILURE_CHECKS = {
    "selection": lambda res: not res.tool_selection_match,
    "args": lambda res: res.arg_validity_rate < 1.0,
    "retry": lambda res: not res.no_redundant_retries,
    "order": lambda res: not res.order_match,
}


def run_tool_correctness(cases: list[dict[str, Any]]) -> tuple[dict[str, float], list[str]]:
    from ai_engineer_lab.evaluation.tool_correctness import (
        ToolCall,
        ToolExpectation,
        evaluate_tool_calls,
    )

    totals = dict.fromkeys(_TOOL_FAILURE_CHECKS, 0)
    caught = dict.fromkeys(_TOOL_FAILURE_CHECKS, 0)
    false_failures = 0
    pass_total = 0
    scores: list[float] = []
    notes: list[str] = []

    for case in cases:
        raw_exp = case["expectation"]
        exp = ToolExpectation(
            expected_tools=tuple(raw_exp.get("expected_tools", ())),
            forbidden_tools=tuple(raw_exp.get("forbidden_tools", ())),
            required_args=dict(raw_exp.get("required_args", {})),
            arg_schemas=dict(raw_exp.get("arg_schemas", {})),
            max_retries_per_tool=int(raw_exp.get("max_retries_per_tool", 1)),
            require_order=bool(raw_exp.get("require_order", False)),
        )
        calls = [ToolCall(name=c["name"], args=dict(c.get("args", {})), status=c.get("status", "ok")) for c in case["calls"]]
        res = evaluate_tool_calls(calls, exp)
        scores.append(res.score)

        if case["expected_pass"]:
            pass_total += 1
            if res.score < 1.0:
                false_failures += 1
                notes.append(f"unexpected failure on {case['id']}: {'; '.join(res.issues)}")
        elif (checker := _TOOL_FAILURE_CHECKS.get(case.get("failure_kind", ""))) is not None:
            kind = case["failure_kind"]
            totals[kind] += 1
            if checker(res):
                caught[kind] += 1

    notes.append(f"{len(cases)} tool-call correctness cases evaluated")
    return {
        "tool_selection_detection_rate": _rate(caught["selection"], totals["selection"]),
        "arg_validity_detection_rate": _rate(caught["args"], totals["args"]),
        "redundant_retry_detection_rate": _rate(caught["retry"], totals["retry"]),
        "order_detection_rate": _rate(caught["order"], totals["order"]),
        "false_failure_rate": _rate(false_failures, pass_total),
        "mean_correctness_score": round(sum(scores) / len(scores), 4) if scores else 0.0,
    }, notes


# ── orchestration and reporting ──────────────────────────────────────────────


def load_json(path: Path) -> Any:
    return json.loads(path.read_text())


def run_suite(
    name: str, *, rules: dict[str, Any], baseline: dict[str, Any], require_all: bool
) -> SuiteResult:
    result = SuiteResult(name)
    started = time.perf_counter()
    try:
        if name == "scorers":
            result.metrics, result.notes = run_scorers()
        elif name == "guardrails":
            result.metrics, result.notes = run_guardrails(load_json(GUARDRAIL_CASES)["cases"])
        elif name == "faithfulness":
            result.metrics, result.notes = run_faithfulness(load_json(FAITHFULNESS_SET)["cases"])
        elif name == "tool_correctness":
            result.metrics, result.notes = run_tool_correctness(
                load_json(TOOL_CORRECTNESS_SET)["cases"]
            )
        else:
            dsn = os.getenv(DSN_VARIABLE)
            if not dsn:
                result.status = "fail" if require_all else "skipped"
                reason = f"{DSN_VARIABLE} is not set: retrieval needs a PostgreSQL with pgvector"
                (result.failures if require_all else result.notes).append(reason)
                return result
            result.metrics, result.notes = run_retrieval(dsn, load_json(RETRIEVAL_SET))
    except Exception as exc:  # a suite that cannot run is a failed gate, never a silent pass
        result.status = "fail"
        result.failures.append(f"could not run: {type(exc).__name__}: {exc}")
        return result
    finally:
        result.seconds = round(time.perf_counter() - started, 2)
    result.failures += check_metrics(
        result.metrics,
        rules["suites"][name],
        baseline.get(name, {}),
        float(rules.get("tolerance", 0.02)),
    )
    result.status = "fail" if result.failures else "pass"
    return result


def _metric_bound(rule: dict[str, float]) -> str:
    if "min" in rule:
        return f">= {rule['min']}"
    if "max" in rule:
        return f"<= {rule['max']}"
    return "reported"


def _render_suite_markdown(
    result: SuiteResult, rules: dict[str, Any], baseline: dict[str, Any]
) -> list[str]:
    icon = {"pass": "pass", "fail": "FAIL", "skipped": "skipped"}[result.status]
    lines = [f"### {result.name}: {icon} ({result.seconds}s)", ""]
    if result.metrics:
        lines += [
            "| metric | value | floor / ceiling | accepted baseline |",
            "|---|---|---|---|",
        ]
        suite_rules = rules["suites"].get(result.name, {})
        suite_baseline = baseline.get(result.name, {})
        for key, value in sorted(result.metrics.items()):
            bound = _metric_bound(suite_rules.get(key, {}))
            lines.append(f"| {key} | {value} | {bound} | {suite_baseline.get(key, '-')} |")
        lines.append("")
    lines += [f"- **{failure}**" for failure in result.failures]
    lines += [f"- {note}" for note in result.notes]
    lines.append("")
    return lines


def render_markdown(
    results: list[SuiteResult], rules: dict[str, Any], baseline: dict[str, Any]
) -> str:
    verdict = "FAILED" if any(r.status == "fail" for r in results) else "passed"
    lines = [f"## Quality gate {verdict}", ""]
    for result in results:
        lines += _render_suite_markdown(result, rules, baseline)
    return "\n".join(lines)


def write_reports(results: list[SuiteResult], markdown: str) -> None:
    REPORT_DIR.mkdir(exist_ok=True)
    (REPORT_DIR / "quality_gate.json").write_text(
        json.dumps([asdict(r) for r in results], indent=2) + "\n"
    )
    (REPORT_DIR / "quality_gate.md").write_text(markdown + "\n")
    summary = os.getenv("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(markdown + "\n")


def update_baseline(
    results: list[SuiteResult], baseline: dict[str, Any], rules: dict[str, Any]
) -> dict[str, Any]:
    """Accept the current numbers of every suite that ran and passed its floors, for the metrics that have rules."""
    updated = {name: dict(values) for name, values in baseline.items()}
    for result in results:
        if result.status == "skipped" or any(
            "floor" in f or "ceiling" in f for f in result.failures
        ):
            continue
        keep = rules["suites"].get(result.name, {})
        updated[result.name] = {k: v for k, v in sorted(result.metrics.items()) if k in keep}
    return updated


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--suite", action="append", choices=SUITES, help="run only this suite (repeatable)"
    )
    parser.add_argument(
        "--require-all", action="store_true", help="a suite that cannot run fails the gate"
    )
    parser.add_argument(
        "--update-baseline", action="store_true", help="accept today's numbers as the baseline"
    )
    args = parser.parse_args(argv)

    # The scorers log to MLflow. Never to whichever server the developer's .env names (a live one): a throwaway SQLite
    # database (MLflow 3 no longer accepts the file store), with its artifacts beside it, unless
    # GATE_MLFLOW_TRACKING_URI says otherwise. Set before anything reads the settings.
    scratch = Path(tempfile.mkdtemp(prefix="quality-gate-mlflow-"))
    os.environ["MLFLOW_TRACKING_URI"] = (
        os.getenv("GATE_MLFLOW_TRACKING_URI") or f"sqlite:///{scratch / 'mlflow.db'}"
    )
    os.chdir(scratch)  # a SQLite backend puts artifacts in ./mlruns, relative to where it runs

    rules = load_json(RULES_PATH)
    baseline = load_json(BASELINE_PATH) if BASELINE_PATH.exists() else {}
    results = [
        run_suite(name, rules=rules, baseline=baseline, require_all=args.require_all)
        for name in (args.suite or SUITES)
    ]
    markdown = render_markdown(results, rules, baseline)
    print(markdown)
    write_reports(results, markdown)
    if args.update_baseline:
        BASELINE_PATH.write_text(
            json.dumps(update_baseline(results, baseline, rules), indent=2) + "\n"
        )
        print(f"baseline written to {BASELINE_PATH}: review the diff before committing it")
        return 0
    return 1 if any(r.status == "fail" for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
