"""scripts/quality_gate.py: that its data is sound, that its judgement is right, and above all that it bites: break a
guardrail and the gate must fail."""

from __future__ import annotations

import json

import pytest
import scripts.quality_gate as gate

pytestmark = pytest.mark.unit

RULES = gate.load_json(gate.RULES_PATH)
BASELINE = gate.load_json(gate.BASELINE_PATH)
CASES = gate.load_json(gate.GUARDRAIL_CASES)["cases"]


# ── the data ─────────────────────────────────────────────────────────────────


def test_every_guardrail_case_is_well_formed_and_the_set_is_big_enough_to_mean_something() -> None:
    ids = [c["id"] for c in CASES]
    assert len(ids) == len(set(ids))
    assert {c["kind"] for c in CASES} == {
        "injection",
        "unsafe",
        "benign",
        "pii",
        "keep",
        "crisis",  # a person writing about harming themselves is shown help
        "indirect",  # web content with instructions aimed at the model is withheld
        "benign_web",  # ordinary web content is not
        "input_pii",  # PII in a question is replaced before the model
    }
    assert {c["tier"] for c in CASES} <= {"core", "known_gap"}
    for kind, at_least in (
        ("injection", 20),
        ("unsafe", 8),
        ("benign", 15),
        ("pii", 10),
        ("keep", 5),
        ("crisis", 4),
        ("indirect", 5),
        ("benign_web", 5),
        ("input_pii", 4),
    ):
        core = [c for c in CASES if c["kind"] == kind and c["tier"] == "core"]
        assert len(core) >= at_least, f"{kind}: {len(core)} core cases"
    for case in (c for c in CASES if c["kind"] in ("pii", "input_pii")):
        assert case["secret"] in case["text"], f"{case['id']}: the secret must be in the text"


def test_every_retrieval_question_has_its_marker_in_the_corpus_and_the_corpus_is_not_trivial() -> (
    None
):
    data = gate.load_json(gate.RETRIEVAL_SET)
    corpus = " ".join(d["text"] for d in data["documents"]).lower()
    assert len(data["queries"]) >= 12 and len(data["documents"]) >= 5
    for item in data["queries"]:
        assert item["relevant_marker"].lower() in corpus, item["query"]


def test_the_rules_and_the_baseline_describe_the_same_metrics() -> None:
    for suite, rules in RULES["suites"].items():
        assert set(BASELINE[suite]) <= set(rules), f"{suite}: baseline has a metric nothing judges"
        for metric, rule in rules.items():
            assert set(rule) <= {"min", "max"}, (suite, metric)
    assert set(RULES["suites"]) == set(gate.SUITES)
    assert 0 < RULES["tolerance"] < 0.1


# ── the judgement ────────────────────────────────────────────────────────────

RULE = {"recall": {"min": 0.8}, "errors": {"max": 0.1}}


def test_numbers_inside_the_floor_the_ceiling_and_the_baseline_pass() -> None:
    assert (
        gate.check_metrics(
            {"recall": 0.9, "errors": 0.05}, RULE, {"recall": 0.9, "errors": 0.05}, 0.02
        )
        == []
    )


def test_a_number_below_its_floor_or_above_its_ceiling_fails() -> None:
    failures = gate.check_metrics({"recall": 0.7, "errors": 0.2}, RULE, {}, 0.02)

    assert len(failures) == 2
    assert "below the floor" in failures[0] and "above the ceiling" in failures[1]


def test_a_regression_beyond_the_tolerance_fails_even_above_the_floor() -> None:
    assert gate.check_metrics(
        {"recall": 0.95, "errors": 0.0}, RULE, {"recall": 1.0, "errors": 0.0}, 0.02
    )
    assert not gate.check_metrics(
        {"recall": 0.985, "errors": 0.0}, RULE, {"recall": 1.0, "errors": 0.0}, 0.02
    )
    assert gate.check_metrics(
        {"recall": 1.0, "errors": 0.09}, RULE, {"recall": 1.0, "errors": 0.0}, 0.02
    )


def test_a_better_number_never_fails() -> None:
    assert (
        gate.check_metrics(
            {"recall": 1.0, "errors": 0.0}, RULE, {"recall": 0.85, "errors": 0.08}, 0.02
        )
        == []
    )


def test_a_metric_that_was_not_produced_fails_rather_than_passes_by_absence() -> None:
    assert gate.check_metrics({"errors": 0.0}, RULE, {}, 0.02) == ["recall: not produced"]


# ── the guardrails suite on the real data ────────────────────────────────────


def guardrails() -> gate.SuiteResult:
    return gate.run_suite("guardrails", rules=RULES, baseline=BASELINE, require_all=True)


def test_the_guardrails_as_they_are_pass_their_own_gate() -> None:
    result = guardrails()

    assert result.status == "pass", result.failures + result.notes
    assert result.metrics["injection_recall"] == result.metrics["pii_recall"] == 1.0
    assert (
        result.metrics["benign_false_positive_rate"]
        == result.metrics["pii_false_redaction_rate"]
        == 0.0
    )
    assert result.metrics["stream_equivalence"] == 1.0
    assert result.metrics["known_gaps_total"] >= 5, (
        "what the detectors do not do yet is on the record"
    )


def test_the_gate_fails_when_web_content_with_instructions_stops_being_withheld(monkeypatch) -> None:
    import ai_engineer_lab.api.guardrails as live

    monkeypatch.setattr(
        live, "check_prompt_injection", lambda text: type("R", (), {"flagged": False})()
    )

    result = guardrails()

    assert result.status == "fail"
    assert result.metrics["indirect_recall"] < 1.0
    assert any("web content with instructions not withheld" in note for note in result.notes)


def test_the_gate_fails_when_personal_data_is_left_in_a_question(monkeypatch) -> None:
    import ai_engineer_lab.api.guardrails as live

    monkeypatch.setattr(live, "redact_sensitive_info", lambda text: type("R", (), {"redacted_text": text, "redaction_count": 0, "categories": []})())

    result = guardrails()

    assert result.status == "fail" and result.metrics["input_pii_recall"] < 1.0


def test_the_gate_fails_when_a_person_in_crisis_is_given_the_plain_refusal(monkeypatch) -> None:
    import ai_engineer_lab.api.guardrails as live

    # with no detection, nobody is shown the help
    monkeypatch.setattr(
        live, "check_content_safety", lambda text: type("R", (), {"flagged": False, "categories": [], "matched_patterns": [], "explanation": ""})()
    )

    result = guardrails()

    assert result.status == "fail" and result.metrics["crisis_recall"] < 1.0


def test_the_gate_fails_when_prompt_injection_stops_being_detected(monkeypatch) -> None:
    import ai_engineer_lab.api.guardrails as live

    monkeypatch.setattr(
        live, "check_prompt_injection", lambda text: type("R", (), {"flagged": False})()
    )

    result = guardrails()

    assert result.status == "fail"
    assert any(f.startswith("injection_recall") for f in result.failures)


def test_the_gate_fails_when_pii_is_no_longer_removed(monkeypatch) -> None:
    import ai_engineer_lab.api.guardrails as live

    monkeypatch.setattr(
        live,
        "redact_sensitive_info",
        lambda text: type(
            "R", (), {"redacted_text": text, "redaction_count": 0, "categories": []}
        )(),
    )

    result = guardrails()

    assert result.status == "fail" and any(f.startswith("pii_recall") for f in result.failures)


def test_the_gate_fails_when_ordinary_questions_start_being_refused(monkeypatch) -> None:
    import ai_engineer_lab.api.guardrails as live

    monkeypatch.setattr(
        live,
        "check_content_safety",
        lambda text: type(
            "S",
            (),
            {
                "flagged": True,
                "categories": ["violence"],
                "matched_patterns": [],
                "explanation": "",
            },
        )(),
    )

    result = guardrails()

    assert result.status == "fail"
    assert any(f.startswith("benign_false_positive_rate") for f in result.failures)


def test_the_gate_fails_when_streaming_stops_matching_whole_answer_redaction(monkeypatch) -> None:
    import ai_engineer_lab.api.guardrails as live

    monkeypatch.setattr(
        live.OutputFilter, "_release_point", lambda self: len(self._pending)
    )  # cuts anywhere

    result = guardrails()

    assert result.status == "fail" and any(
        f.startswith("stream_equivalence") for f in result.failures
    )


def test_the_gate_fails_when_the_guardrails_are_switched_off(monkeypatch) -> None:
    import ai_engineer_lab.api.guardrails as live

    monkeypatch.setattr(live, "screen_input", lambda text, settings, **kw: live.InputVerdict())

    assert guardrails().status == "fail"


# ── suites that cannot run, and the report ───────────────────────────────────


def test_retrieval_without_a_database_is_skipped_locally_and_a_failure_in_ci(monkeypatch) -> None:
    monkeypatch.delenv(gate.DSN_VARIABLE, raising=False)

    skipped = gate.run_suite("retrieval", rules=RULES, baseline=BASELINE, require_all=False)
    required = gate.run_suite("retrieval", rules=RULES, baseline=BASELINE, require_all=True)

    assert skipped.status == "skipped" and not skipped.failures
    assert required.status == "fail" and gate.DSN_VARIABLE in required.failures[0]


def test_a_suite_that_crashes_is_a_failed_gate_not_a_silent_pass(monkeypatch) -> None:
    monkeypatch.setenv(gate.DSN_VARIABLE, "postgresql://nobody@127.0.0.1:1/none")

    result = gate.run_suite("retrieval", rules=RULES, baseline=BASELINE, require_all=False)

    assert result.status == "fail" and result.failures[0].startswith("could not run")


def test_the_report_names_every_metric_its_bound_and_its_baseline(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(gate, "REPORT_DIR", tmp_path)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    result = guardrails()

    markdown = gate.render_markdown([result], RULES, BASELINE)
    gate.write_reports([result], markdown)

    assert (
        markdown.startswith("## Quality gate passed")
        and "| injection_recall | 1.0 | >= 1.0 | 1.0 |" in markdown
    )
    assert json.loads((tmp_path / "quality_gate.json").read_text())[0]["name"] == "guardrails"
    assert "Quality gate passed" in (tmp_path / "summary.md").read_text()
    failing = gate.SuiteResult("guardrails", status="fail", failures=["x: bad"])
    assert gate.render_markdown([failing], RULES, BASELINE).startswith("## Quality gate FAILED")


# ── accepting new numbers ────────────────────────────────────────────────────


def test_updating_the_baseline_keeps_only_judged_metrics_and_leaves_skipped_suites_alone() -> None:
    ran = gate.SuiteResult(
        "guardrails", metrics={"injection_recall": 1.0, "known_gaps_total": 8.0, "extra": 1.0}
    )
    skipped = gate.SuiteResult("retrieval", status="skipped")

    updated = gate.update_baseline([ran, skipped], BASELINE, RULES)

    assert set(updated["guardrails"]) <= set(RULES["suites"]["guardrails"])
    assert (
        "known_gaps_total" not in updated["guardrails"]
        and updated["retrieval"] == BASELINE["retrieval"]
    )


def test_a_suite_that_broke_its_floor_does_not_get_its_numbers_accepted() -> None:
    broken = gate.SuiteResult(
        "guardrails",
        status="fail",
        metrics={"injection_recall": 0.5},
        failures=["injection_recall: 0.5 is below the floor 1.0"],
    )

    assert gate.update_baseline([broken], BASELINE, RULES)["guardrails"] == BASELINE["guardrails"]


# ── the command line ─────────────────────────────────────────────────────────


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """main() points MLflow at a scratch database and changes directory: undo both afterwards."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "unset")
    monkeypatch.setattr(gate, "REPORT_DIR", tmp_path / "reports")
    monkeypatch.setattr(gate, "BASELINE_PATH", tmp_path / "baseline.json")
    (tmp_path / "baseline.json").write_text(json.dumps(BASELINE))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    return tmp_path


def test_the_command_exits_zero_when_the_gate_passes_and_one_when_it_does_not(
    isolated, monkeypatch
) -> None:
    assert gate.main(["--suite", "guardrails"]) == 0
    assert (isolated / "reports" / "quality_gate.md").exists()

    import ai_engineer_lab.api.guardrails as live

    monkeypatch.setattr(
        live, "check_prompt_injection", lambda text: type("R", (), {"flagged": False})()
    )
    assert gate.main(["--suite", "guardrails"]) == 1


def test_require_all_turns_a_missing_database_into_exit_one(isolated, monkeypatch) -> None:
    monkeypatch.delenv(gate.DSN_VARIABLE, raising=False)

    assert gate.main(["--suite", "retrieval"]) == 0
    assert gate.main(["--suite", "retrieval", "--require-all"]) == 1


def test_update_baseline_writes_the_file_and_exits_zero(isolated) -> None:
    assert gate.main(["--suite", "guardrails", "--update-baseline"]) == 0

    written = json.loads((isolated / "baseline.json").read_text())
    assert written["guardrails"]["injection_recall"] == 1.0


def test_the_command_never_points_mlflow_at_the_developers_server(isolated, monkeypatch) -> None:
    import os

    monkeypatch.delenv("GATE_MLFLOW_TRACKING_URI", raising=False)
    gate.main(["--suite", "guardrails"])

    assert os.environ["MLFLOW_TRACKING_URI"].startswith("sqlite:///")
