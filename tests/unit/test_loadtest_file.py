"""The load test file stays importable and hits only routes that exist.

Importing Locust patches the standard library with gevent, which must not happen inside the pytest
process, so the file is loaded in a separate interpreter and reports back as JSON.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from ai_engineer_lab.api.main import app
from fastapi.routing import APIRoute

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
LOCUSTFILE = ROOT / "loadtests" / "locustfile.py"

PROBE = textwrap.dedent(
    """
    import importlib.util, json, sys
    sys.path[:0] = [{root!r}, {src!r}]
    spec = importlib.util.spec_from_file_location("locustfile_under_test", {file!r})
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    import ai_engineer_lab.prompts.registry as registry
    print(json.dumps({{
        "tasks": sorted({{task.__name__ for task in module.ApiUser.tasks}}),
        "credentials": module._credentials(),
        "prompt_runs_match_templates": all(
            sorted(run["variables"]) == registry.get(run["prompt_name"]).variables
            for run in module.PROMPT_RUNS
        ),
    }}))
    """
)


def _probe(monkeypatch, **env) -> dict:
    if importlib.util.find_spec("locust") is None:  # find_spec does not import it
        pytest.skip("locust is not installed")
    environment = {"PATH": "", "LOAD_TEST_COOKIE": "", "LOAD_TEST_BEARER": ""}
    environment.update(env)
    code = PROBE.format(root=str(ROOT), src=str(ROOT / "src"), file=str(LOCUSTFILE))
    result = subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        timeout=60,
        env=environment,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-500:]
    return json.loads(result.stdout.strip().splitlines()[-1])


LOADER = textwrap.dedent(
    """
    import importlib.util, json, os, sys
    sys.path[:0] = [{root!r}, {src!r}]
    spec = importlib.util.spec_from_file_location("locustfile_under_test", {file!r})
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    payload = json.loads(os.environ.get("PROBE_INPUT") or "null")
    """
)

# Server-sent events as the API writes them: a line for the name, a line for the data, a blank line.
STREAM_HELPERS = """
import requests

def ev(name, data):
    return ["event: " + name, "data: " + json.dumps(data), ""]

def read(lines, clock=lambda: 1.0):
    return m.read_stream(iter(lines), clock=clock)

def verdict(lines):
    return m.judge_stream(read(lines))

TOKEN = ev("token", {"content": "Paris"})
DONE = ev("done", {"total_tokens": 30, "input_tokens": 20, "output_tokens": 10, "ttft_ms": 400})
"""


def _run(snippet: str, payload=None, **env):
    """Run ``snippet`` with the load test file loaded as ``m``; it sets ``out``, which comes back as JSON."""
    if importlib.util.find_spec("locust") is None:
        pytest.skip("locust is not installed")
    environment = {"PATH": "", "LOAD_TEST_COOKIE": "", "LOAD_TEST_BEARER": ""}
    environment.update(env)
    environment["PROBE_INPUT"] = json.dumps(payload)
    code = (
        LOADER.format(root=str(ROOT), src=str(ROOT / "src"), file=str(LOCUSTFILE))
        + STREAM_HELPERS
        + textwrap.dedent(snippet)
        + "\nprint(json.dumps(out))\n"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        timeout=60,
        env=environment,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-800:]
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_every_task_posts_to_a_route_the_api_serves(monkeypatch) -> None:
    probe = _probe(monkeypatch, LOAD_TEST_INCLUDE_RAG="1", LOAD_TEST_INCLUDE_JUDGE="1")
    served = {route.path for route in app.routes if isinstance(route, APIRoute)}
    source = LOCUSTFILE.read_text()

    for path in ("/chat", "/chat/agent", "/prompt-lab/run", "/health", "/rag/query", "/eval/judge"):
        assert path in served, path
        assert f'"{path}"' in source, path
    assert set(probe["tasks"]) == {"chat", "agent", "prompt_lab", "health", "rag_query", "judge"}


def test_the_optional_routes_are_off_unless_asked_for(monkeypatch) -> None:
    assert set(_probe(monkeypatch)["tasks"]) == {"chat", "agent", "prompt_lab", "health"}


def test_a_session_cookie_comes_with_the_csrf_token_the_api_expects(monkeypatch) -> None:
    from ai_engineer_lab.authentication.repository import token_hash

    creds = _probe(monkeypatch, LOAD_TEST_COOKIE="abc123")["credentials"]

    assert creds["cookies"] == {"app_session": "abc123"}
    assert creds["headers"]["X-CSRF-Token"] == token_hash("abc123")


def test_a_bearer_token_is_sent_as_authorization_and_wins_over_a_cookie(monkeypatch) -> None:
    creds = _probe(monkeypatch, LOAD_TEST_BEARER="tok", LOAD_TEST_COOKIE="abc")["credentials"]

    assert creds == {"headers": {"Authorization": "Bearer tok"}, "cookies": {}}


def test_the_sample_prompt_runs_use_real_templates_and_variables(monkeypatch) -> None:
    assert _probe(monkeypatch)["prompt_runs_match_templates"] is True


def test_every_task_has_a_tag_to_run_it_alone(monkeypatch) -> None:
    tags = _run("out = {t.__name__: sorted(t.locust_tag_set) for t in m.ApiUser.tasks}")

    assert tags == {
        "chat": ["chat"],
        "agent": ["agent"],
        "prompt_lab": ["prompt-lab"],
        "health": ["gateway"],
    }


def test_a_429_is_told_by_who_sent_it(monkeypatch) -> None:
    from ai_engineer_lab.clients.provider_limits import BUSY_MESSAGE

    bodies = {
        # APISIX wraps its rejected_msg; the one for a busy model reads much like ours, but is the gateway's.
        "gateway": {"error_msg": "Too many requests from this address. Please slow down."},
        "gateway_busy": {"error_msg": "The model is busy. Please retry shortly."},
        "organization": {"detail": "organization request rate exceeded", "scope": "organization"},
        "user": {"detail": "daily token budget exceeded", "daily_limit": 10},
        "provider": {"detail": BUSY_MESSAGE, "scope": "provider", "retry_after_seconds": 10},
        # The prompt lab raises HTTPException(429, BUSY_MESSAGE): a detail and nothing else.
        "prompt_lab": {"detail": BUSY_MESSAGE},
        "no_source": {"message": "slow down"},
    }
    got = _run(
        """
        raw = {k: json.dumps(v) for k, v in payload.items()}
        raw.update(html="<html>429</html>", empty="", a_list="[]")
        out = {k: m.classify_429(v) for k, v in raw.items()}
        """,
        bodies,
    )

    assert got == {
        "gateway": "gateway",
        "gateway_busy": "gateway",
        "organization": "app",
        "user": "app",
        "provider": "provider",
        "prompt_lab": "provider",
        "no_source": "unknown",
        "html": "unknown",
        "empty": "unknown",
        "a_list": "unknown",
    }


def test_a_stream_counts_as_complete_only_with_a_done_event_and_text(monkeypatch) -> None:
    got = _run(
        """
        def broken():
            yield from TOKEN
            raise requests.exceptions.ChunkedEncodingError("peer closed")

        def error(**data):
            return ev("error", data)

        out = {
            "complete": verdict(TOKEN + TOKEN + DONE),
            "keepalive_and_multiline": verdict(
                [": ping", "event: token", 'data: {"content":', 'data: "Paris"}', ""] + DONE
            ),
            "cut_off": verdict(TOKEN + TOKEN),
            "nothing": verdict([]),
            "interrupted": verdict(TOKEN + error(interrupted=True, status=503)),
            "busy": verdict(error(message="busy", status=429)),
            "not_answering": verdict(error(message="down", status=503)),
            "other_error": verdict(error(message="The model could not answer. Reference: abc")),
            "blocked": verdict(ev("blocked", {"reason": "injection"})),
            "length": verdict(TOKEN + ev("done", {"incomplete": "length"})),
            "empty_answer": verdict(ev("done", {"total_tokens": 5})),
            "not_json": verdict(["event: token", "data: not json", ""] + DONE),
            "connection_broke": m.judge_stream(m.read_stream(broken())),
        }
        """
    )

    assert got == {
        "complete": None,
        "keepalive_and_multiline": None,
        "cut_off": "stream closed without a done event",
        "nothing": "stream closed with no answer",
        "interrupted": "answer interrupted (error event, interrupted)",
        "busy": "model busy (429 in the stream)",
        "not_answering": "model not answering (503 in the stream)",
        "other_error": "error event in the stream",
        "blocked": "blocked by the guardrails",
        "length": "incomplete answer (length)",
        "empty_answer": "done with an empty answer",
        "not_json": "malformed stream (an event was not JSON)",
        "connection_broke": "connection broke mid-stream (ChunkedEncodingError)",
    }


def test_the_first_token_is_timed_when_its_event_arrives(monkeypatch) -> None:
    got = _run(
        """
        ticks = iter([5.0, 6.0, 7.0])
        stream = read(TOKEN + TOKEN + DONE, clock=lambda: next(ticks))
        out = {"first_token_at": stream.first_token_at, "text": "".join(stream.text)}
        """
    )

    assert got == {"first_token_at": 5.0, "text": "ParisParis"}


def test_models_take_turns_and_each_is_asked_the_same_questions(monkeypatch) -> None:
    got = _run(
        """
        questions = ["q0", "q1", "q2"]
        out = {
            "two": [m.choose(n, ["A", "B"], questions) for n in range(8)],
            "none": [m.choose(n, [], ["q0", "q1"]) for n in range(3)],
        }
        """
    )

    assert got["two"] == [
        ["A", "q0"], ["B", "q0"], ["A", "q1"], ["B", "q1"],
        ["A", "q2"], ["B", "q2"], ["A", "q0"], ["B", "q0"],
    ]  # fmt: skip
    assert got["none"] == [[None, "q0"], [None, "q1"], [None, "q0"]]  # the server's default answers


def test_the_models_to_compare_come_from_the_environment(monkeypatch) -> None:
    snippet = "out = {'models': m.MODELS, 'label': [m._label('A'), m._label(None)]}"

    assert _run(snippet)["models"] == []
    assert _run(snippet, LOAD_TEST_MODEL="Solo")["models"] == ["Solo"]
    several = _run(snippet, LOAD_TEST_MODELS=" Haiku_model, Luna_model ,,", LOAD_TEST_MODEL="Solo")
    assert several == {"models": ["Haiku_model", "Luna_model"], "label": [" [A]", ""]}
    # With one model its rows keep the plain route name: nothing to tell apart.
    assert _run(snippet, LOAD_TEST_MODEL="Solo")["label"] == ["", ""]


PRICING = json.dumps(
    {
        "Haiku_model": {"input_per_1k": 3, "output_per_1k": 15},
        "Luna_model": {"input_per_1k": 1, "output_per_1k": 2},
    }
)

# Five streams on three columns: Haiku answers once and breaks off once, Luna answers twice (one of them
# without naming the model: its done event says which), and a model with no price answers with no token split.
RUN = textwrap.dedent(
    """
    t = m.Totals()

    def finish(model, lines, ttft=100.0, total=1000.0):
        stream = read(lines)
        m.record_stream(t, model, stream, m.judge_stream(stream), ttft, total)

    finish("Haiku_model", TOKEN + DONE)
    finish("Haiku_model", TOKEN + ev("error", {"interrupted": True, "status": 503, "total_tokens": 200,
                                                "input_tokens": 150, "output_tokens": 50}))
    finish("Luna_model", TOKEN + ev("done", {"total_tokens": 40, "input_tokens": 30,
                                              "output_tokens": 10, "ttft_ms": 300}), ttft=200.0, total=2000.0)
    finish(None, TOKEN + ev("done", {"model": "Luna_model", "total_tokens": 5,
                                      "input_tokens": 3, "output_tokens": 2}))
    finish("Other_model", TOKEN + ev("done", {"total_tokens": 40}))
"""
)


def test_the_run_tallies_each_model_apart(monkeypatch) -> None:
    got = _run(
        RUN
        + textwrap.dedent(
            """
    out = {
        name: {
            "outcomes": dict(s.outcomes), "tokens": s.total_tokens, "wasted": s.wasted_tokens,
            "unsplit": s.unsplit, "cost": round(s.cost_usd, 6), "client_ttft": s.client_ttft_ms,
            "server_ttft": s.server_ttft_ms, "total_ms": s.client_total_ms, "output": s.output_tokens,
        }
        for name, s in t.models.items()
    }
    """
        ),
        LOAD_TEST_PRICING=PRICING,
    )

    interrupted = "answer interrupted (error event, interrupted)"
    assert sorted(got) == ["Haiku_model", "Luna_model", "Other_model"]
    # Haiku: (20*3 + 10*15)/1000 for the answer, (150*3 + 50*15)/1000 for the one that broke off.
    assert got["Haiku_model"] == {
        "outcomes": {"ok": 1, interrupted: 1}, "tokens": 230, "wasted": 200, "unsplit": 0,
        "cost": 1.41, "client_ttft": [100.0], "server_ttft": [400], "total_ms": [1000.0], "output": [10],
    }  # fmt: skip
    # Luna: (30*1 + 10*2)/1000 + (3*1 + 2*2)/1000. The latency lists hold complete answers only.
    assert got["Luna_model"]["outcomes"] == {"ok": 2}
    assert got["Luna_model"]["cost"] == 0.057
    assert got["Luna_model"]["client_ttft"] == [200.0, 100.0]
    assert got["Other_model"]["unsplit"] == 1
    assert got["Other_model"]["cost"] == 0  # no price, and no split: nothing to price


def test_the_run_stops_at_a_cap(monkeypatch) -> None:
    snippet = RUN + "\nout = m.over_budget(t)"

    # 315 tokens in all, and 1.41 + 0.057 + 0 dollars.
    assert _run(snippet, LOAD_TEST_MAX_TOKENS="300") == "token cap reached (315 of 300)"
    assert _run(snippet, LOAD_TEST_MAX_TOKENS="400") is None
    assert (
        _run(snippet, LOAD_TEST_PRICING=PRICING, LOAD_TEST_MAX_COST_USD="1")
        == "cost cap reached ($1.4670 of $1.00)"
    )
    assert _run(snippet, LOAD_TEST_PRICING=PRICING, LOAD_TEST_MAX_COST_USD="2") is None
    # A cost cap with no prices cannot fire: nothing is priced.
    assert _run(snippet, LOAD_TEST_MAX_COST_USD="0.0000001") is None


def test_the_table_after_a_run_has_a_column_per_model(monkeypatch) -> None:
    summary = _run(RUN + "\nout = m.format_summary(t)", LOAD_TEST_PRICING=PRICING)
    lines = summary.splitlines()

    def cells(label: str, count: int) -> list[str]:
        line = next(
            line for line in lines if line.strip().startswith(label)
        )  # the row, not a footnote
        return line.split()[-count:]

    assert lines[0] == "load test: 5 /chat streams, by model"
    assert lines[1].split() == ["Haiku_model", "Luna_model", "Other_model"]
    assert cells("streams", 3) == ["2", "2", "1"]
    assert cells("complete answers", 3) == ["1", "2", "1"]
    assert cells("answer interrupted", 3) == ["1", "-", "-"]
    assert cells("whole answer p50", 3) == ["1,000", "1,000", "1,000"]
    assert cells("first token p50, server", 3) == ["400", "300", "n/a"]
    assert cells("cost, all streams", 4) == ["$1.4100", "$0.0570", "no", "price"]
    assert cells("cost per complete answer", 4) == ["$1.41000", "$0.02850", "no", "price"]
    assert cells("answers with no token split", 3) == ["0", "0", "1"]
    # The header and the rows are one width, so the columns line up.
    table = lines[1 : lines.index(next(line for line in lines if "fewer than 20" in line))]
    assert len({len(line) for line in table}) == 1
    assert any("a hint and not a figure" in line for line in lines)
    # Nothing ran: nothing to print.
    assert _run("out = m.format_summary(m.Totals())") == ""
