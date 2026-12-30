"""Load test for the gateway and API: how the limits behave, and where the first bottleneck is.

Run it against the gateway (never the replicas directly, which would bypass the limits being tested):

    # 1. log in with a browser, copy the value of the `app_session` cookie, then in a shell:
    read -rs LOAD_TEST_COOKIE; export LOAD_TEST_COOKIE      # -s keeps it out of your history
    # 2. a small run first: every user waits their turn for the model
    locust -f loadtests/locustfile.py --headless -u 3 -r 1 -t 2m --stop-timeout 30 \
        --host http://localhost:8000

or without a browser UI of its own:  locust -f loadtests/locustfile.py --host http://localhost:8000
and open http://localhost:8089.

One kind of traffic at a time (the tags): ``--tags chat``, ``--tags agent``, ``--tags gateway``
(the /health check), ``--tags prompt-lab``, ``--tags rag``, ``--tags judge``. A mixed run cannot say
which route is the bottleneck, because a /health call takes milliseconds and an agent run tens of seconds.

Authentication: ``LOAD_TEST_COOKIE`` (the session cookie) or ``LOAD_TEST_BEARER`` (a WorkOS access
token). With authentication off on the server, neither is needed. A session cookie is a credential:
use a test account, and log out of it afterwards. Every simulated user shares that one identity, so
the per-user limit (USER_MAX_CONCURRENT_REQUESTS) applies to all of them together.

Comparing models: ``LOAD_TEST_MODELS=Haiku_model,Luna_model``. /chat and /chat/agent requests take turns
between the models, and the question changes only after every model has had it, so each model is asked
the same questions. Without it, no model is named and the server's default (LLM_MODEL) answers.

What to read in the results:
  * A ``429`` is told by who sent it, from the body each one writes:
      "<route> (limited: gateway)"  APISIX (`error_msg`): a rate, connection or per-address limit
      "<route> (limited: app)"      the app's own limits: a user's budget or running requests, an
                                    organization's quota. Both are the limits doing their job, and are
                                    reported under their own names so they do not count as failures.
    A 429 that says the MODEL is busy is a failure, under the route's own name: either the provider's
    429 or the app's per-model figures (LLM_GATEWAY_ENDPOINTS) refusing early. The body cannot tell
    those apart; `chat_quota_denied_total{scope=~"provider_.*"}` and `provider_problems_total` can.
    A 429 whose source is unknown is a failure too.
  * ``/chat`` is the whole answer, and counts as a success only if the stream ended with a ``done``
    event that is not ``incomplete`` and carried text. Failures: an ``error`` event (the model busy or
    not answering, or an answer that broke off), a ``blocked`` event, a stream that closed without
    ``done``, a connection that broke mid-stream, an event that was not JSON.
  * ``/chat time-to-first-token`` is the delay before the first streamed token, the number a person
    feels. It is an extra row, so the Aggregated row's request count and requests/s include it: read the
    per-route rows. A request that failed before any token is not in it.
  * With several models, each has its own rows in Locust's table ("/chat [Haiku_model]").
  * At the end the run prints a table with one column per model: streams, complete answers, each kind
    of failure, the first-token delay as the client saw it and as the server measured it (``ttft_ms``),
    the time to the whole answer, output tokens per answer, tokens (and how many were wasted on streams
    that failed), cost, and cost per complete answer. The delay and token rows count complete answers
    only, so read them with the failure rows: a model that fails more can look faster. A large gap
    between client and server first token is time spent in the gateway, in admission, or in buffering.
Compare with the Grafana dashboards while it runs (Overview, Gateway).

Environment:
  LOAD_TEST_COOKIE / LOAD_TEST_BEARER   credentials (see above)
  LOAD_TEST_MODELS                      endpoint names to compare, comma-separated (see above)
  LOAD_TEST_MODEL                       one endpoint name (what LOAD_TEST_MODELS holds, for one model)
  LOAD_TEST_INCLUDE_RAG=1               also ask /rag/query (needs documents indexed for the account)
  LOAD_TEST_INCLUDE_JUDGE=1             also run /eval/judge (admin only, slow: one model call per trace)
  LOAD_TEST_PRICING                     prices, in the shape of the app's LLM_PRICING (per 1,000 tokens):
                                        {"Haiku_model": {"input_per_1k": 0.001, "output_per_1k": 0.005}}
                                        The value of LLM_PRICING in .env works as it is. A model with no
                                        price is shown as "no price" and is not counted in the cost cap.
  LOAD_TEST_MAX_TOKENS                  stop the run once the /chat answers have used this many tokens
  LOAD_TEST_MAX_COST_USD                stop the run once they have cost this much (needs the prices)

The caps count /chat answers only: the other routes report no usage, and one agent run makes several
model calls. They are per Locust process, and "stop" is Locust's own: users finish the request they are
in (within --stop-timeout) and take no new ones. A provider-side spend limit and the test account's
daily token budget are the stronger caps, since this process can die and usage is counted at the end of
an answer.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import os
import random
import time
import uuid
from collections import Counter

# Locust first: importing it patches the standard library with gevent, and that must happen before
# `ssl` (which `requests` loads) is imported, or the patch recurses.
from locust import HttpUser, between, events, tag, task

import gevent  # isort: skip
import requests  # isort: skip


def _parse_pricing(raw: str | None) -> dict[str, tuple[float, float]]:
    """``LOAD_TEST_PRICING`` as {model: (input, output) USD per 1,000 tokens}; empty when not set."""
    if not raw:
        return {}
    try:
        return {
            name: (float(price["input_per_1k"]), float(price["output_per_1k"]))
            for name, price in json.loads(raw).items()
        }
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError(
            "LOAD_TEST_PRICING must look like LLM_PRICING: "
            '{"Haiku_model": {"input_per_1k": 0.001, "output_per_1k": 0.005}}'
        ) from exc


COOKIE = os.environ.get("LOAD_TEST_COOKIE", "")
BEARER = os.environ.get("LOAD_TEST_BEARER", "")
MODELS = [
    name.strip()
    for name in (
        os.environ.get("LOAD_TEST_MODELS") or os.environ.get("LOAD_TEST_MODEL") or ""
    ).split(",")
    if name.strip()
]
INCLUDE_RAG = os.environ.get("LOAD_TEST_INCLUDE_RAG") == "1"
INCLUDE_JUDGE = os.environ.get("LOAD_TEST_INCLUDE_JUDGE") == "1"
MAX_TOKENS = int(os.environ.get("LOAD_TEST_MAX_TOKENS") or 0)
MAX_COST_USD = float(os.environ.get("LOAD_TEST_MAX_COST_USD") or 0)
PRICING = _parse_pricing(os.environ.get("LOAD_TEST_PRICING"))

# Short, cheap questions: the point is the limits and the queueing, not the model's essay writing.
QUESTIONS = [
    "What is the capital of France?",
    "Explain MLflow in one sentence.",
    "What is 12 * 7?",
    "Name three uses of Redis.",
    "What does a load balancer do?",
]
AGENT_QUESTIONS = ["What is 1234 * 5678?", "What is langgraph?", "What is the capital of India?"]
PROMPT_RUNS = [
    {
        "prompt_name": "summarize",
        "variables": {
            "text": "MLflow tracks experiments and models.",
            "style": "one short sentence",
        },
    },
    {
        "prompt_name": "classify",
        "variables": {"categories": "tech, sports, food", "text": "The kernel scheduler."},
    },
]

# The start of clients/provider_limits.py BUSY_MESSAGE. The prompt lab answers a busy model with a plain
# {"detail": ...} and no `scope`, so the text is the only thing that marks it (a test keeps them equal).
PROVIDER_BUSY_TEXT = "The model is busy right now"

# The column of a stream whose model is unknown: no model was named and no done/error event said which.
UNNAMED = "(server default)"


def _credentials() -> dict:
    headers: dict[str, str] = {}
    cookies: dict[str, str] = {}
    if BEARER:
        headers["Authorization"] = f"Bearer {BEARER}"
    elif COOKIE:
        cookies["app_session"] = COOKIE
        # The API's CSRF check wants the SHA-256 of the session token on state-changing requests.
        headers["X-CSRF-Token"] = hashlib.sha256(COOKIE.encode()).hexdigest()
    return {"headers": headers, "cookies": cookies}


# ── which model, which question ──────────────────────────────────────────────

_chat_turns = itertools.count()
_agent_turns = itertools.count()


def choose(n: int, models: list[str], questions: list[str]) -> tuple[str | None, str]:
    """The model and the question of request number ``n``.

    The models take turns, and the question changes only after every model has had it: each question goes
    to each model equally, so a comparison is on the same questions. With no model named (``None``) the
    server's default answers and the questions simply cycle. Not random, so two runs ask the same things.
    """
    turns = max(len(models), 1)
    return (models[n % turns] if models else None), questions[(n // turns) % len(questions)]


def _label(model: str | None) -> str:
    """The suffix of a Locust row's name: with several models each gets its own rows."""
    return f" [{model}]" if model and len(MODELS) > 1 else ""


# ── who said 429 ─────────────────────────────────────────────────────────────


def classify_429(body: str) -> str:
    """Who answered a 429, read from the body each one writes: "gateway", "provider", "app" or "unknown".

    APISIX wraps its rejected_msg as {"error_msg": ...}; the app's handlers answer {"detail": ...}, and
    a busy or unreachable model adds "scope": "provider" (api/errors.py) except in the prompt lab.
    """
    try:
        parsed = json.loads(body)
    except ValueError:
        return "unknown"
    if not isinstance(parsed, dict):
        return "unknown"
    if "error_msg" in parsed:
        return "gateway"
    if parsed.get("scope") == "provider" or PROVIDER_BUSY_TEXT in str(parsed.get("detail", "")):
        return "provider"
    return "app" if "detail" in parsed else "unknown"


def _answer_429(response, name: str) -> None:
    """A limit's 429 is expected and reported under its own name; the model's, or an unknown one, is a failure."""
    source = classify_429(response.text)
    if source in ("gateway", "app"):
        response.request_meta["name"] = f"{name} (limited: {source})"
        response.success()
    elif source == "provider":
        response.failure("429: the model is busy")
    else:
        response.failure(f"429 from an unknown source: {response.text[:120]}")


# ── a /chat stream, and whether it finished ──────────────────────────────────


class Stream:
    """What one /chat response held: its events, and when the first token arrived."""

    def __init__(self) -> None:
        self.first_token_at: float | None = None
        self.text: list[str] = []
        self.done: dict | None = None
        self.error: dict | None = None
        self.blocked: dict | None = None
        self.malformed = 0  # events whose data was not a JSON object
        self.broke: str | None = None  # the network error that cut the stream, by class name


def read_stream(lines, clock=time.perf_counter) -> Stream:
    """Read server-sent events from decoded lines: an event ends at a blank line, its ``data:`` lines are
    joined with newlines, and ``:`` comment lines (keep-alives) are skipped.

    The terminal events of /chat are ``done`` (success), ``error`` (``interrupted`` when the answer broke
    off after text had been sent) and ``blocked``; ``token`` carries ``content``. A connection that breaks
    while being read ends the stream with ``broke`` set instead of raising, so the request is still counted.
    """
    stream = Stream()
    event: str | None = None
    data: list[str] = []

    def dispatch() -> None:
        nonlocal event, data
        name, payload = event, "\n".join(data)
        event, data = None, []
        if name is None and not payload:
            return
        try:
            body = json.loads(payload) if payload else {}
        except ValueError:
            body = None
        if not isinstance(body, dict):
            stream.malformed += 1
        elif name == "token":
            content = body.get("content") or ""
            if content:
                if stream.first_token_at is None:
                    stream.first_token_at = clock()
                stream.text.append(content)
        elif name == "done":
            stream.done = body
        elif name == "error":
            stream.error = body
        elif name == "blocked":
            stream.blocked = body

    try:
        for line in lines:
            if not line:
                dispatch()
            elif not line.startswith(":"):
                field, _, value = line.partition(":")
                value = value[1:] if value.startswith(" ") else value
                if field == "event":
                    event = value
                elif field == "data":
                    data.append(value)
        dispatch()  # an event the server did not end with a blank line
    except requests.RequestException as exc:  # chunked-encoding, connection and read-timeout errors
        stream.broke = type(exc).__name__
    return stream


def judge_stream(stream: Stream) -> str | None:
    """None for a complete answer, else why the stream is not one. The wording is fixed, with no ids or
    counts in it, so that Locust's failure table groups equal causes."""
    if stream.error is not None:
        if stream.error.get("interrupted"):
            return "answer interrupted (error event, interrupted)"
        status = stream.error.get("status")
        if status == 429:
            return "model busy (429 in the stream)"
        if status == 503:
            return "model not answering (503 in the stream)"
        return "error event in the stream"
    if stream.blocked is not None:
        return "blocked by the guardrails"
    if stream.malformed:
        return "malformed stream (an event was not JSON)"
    if stream.broke:
        return f"connection broke mid-stream ({stream.broke})"
    if stream.done is None:
        return (
            "stream closed without a done event" if stream.text else "stream closed with no answer"
        )
    if stream.done.get("incomplete"):
        return f"incomplete answer ({stream.done['incomplete']})"
    if not stream.text:
        return "done with an empty answer"
    return None


def _text_lines(response):
    for raw in response.iter_lines():
        yield raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw


# ── what the run spent, by model ─────────────────────────────────────────────


class ModelStats:
    """What one model's /chat streams did. Only /chat reports usage."""

    def __init__(self) -> None:
        self.outcomes: Counter[str] = (
            Counter()
        )  # "ok", or the reason a stream was not a complete answer
        self.total_tokens = 0
        self.wasted_tokens = 0  # tokens of streams that did not end in a complete answer
        self.unsplit = 0  # answers with only a total: not priced
        self.cost_usd = 0.0
        # The next four are for complete answers only.
        self.client_ttft_ms: list[float] = []
        self.server_ttft_ms: list[float] = []
        self.client_total_ms: list[float] = []
        self.output_tokens: list[int] = []


class Totals:
    """The streams of a run, by model."""

    def __init__(self) -> None:
        self.models: dict[str, ModelStats] = {}
        self.stopped: str | None = None

    def of(self, model: str) -> ModelStats:
        return self.models.setdefault(model, ModelStats())

    @property
    def total_tokens(self) -> int:
        return sum(stats.total_tokens for stats in self.models.values())

    @property
    def cost_usd(self) -> float:
        return sum(stats.cost_usd for stats in self.models.values())


TOTALS = Totals()


def record_stream(
    totals: Totals,
    requested: str | None,
    stream: Stream,
    problem: str | None,
    client_ttft_ms: float | None,
    client_total_ms: float,
) -> None:
    """Add one finished stream to its model's column. ``requested`` is the model the request named; without
    one, the model the stream says answered. An interrupted answer carries its usage on the error event."""
    usage = stream.done or stream.error or {}
    name = requested or usage.get("model") or UNNAMED
    stats = totals.of(name)
    stats.outcomes[problem or "ok"] += 1
    tokens = usage.get("total_tokens") or 0
    stats.total_tokens += tokens
    if problem:
        stats.wasted_tokens += tokens
    tokens_in, tokens_out = usage.get("input_tokens"), usage.get("output_tokens")
    if isinstance(tokens_in, int) and isinstance(tokens_out, int):
        if name in PRICING:
            price_in, price_out = PRICING[name]
            stats.cost_usd += (tokens_in * price_in + tokens_out * price_out) / 1000
    elif tokens:
        stats.unsplit += 1
    if problem is None:
        stats.client_total_ms.append(client_total_ms)
        if client_ttft_ms is not None:
            stats.client_ttft_ms.append(client_ttft_ms)
        if isinstance(usage.get("ttft_ms"), int | float):
            stats.server_ttft_ms.append(usage["ttft_ms"])
        if isinstance(tokens_out, int):
            stats.output_tokens.append(tokens_out)


def over_budget(totals: Totals) -> str | None:
    """Why the run must stop (a cap is reached), or None."""
    if MAX_TOKENS and totals.total_tokens >= MAX_TOKENS:
        return f"token cap reached ({totals.total_tokens:,} of {MAX_TOKENS:,})"
    if MAX_COST_USD and PRICING and totals.cost_usd >= MAX_COST_USD:
        return f"cost cap reached (${totals.cost_usd:.4f} of ${MAX_COST_USD:.2f})"
    return None


def _stop_run(environment, reason: str) -> None:
    """Stop the run, once. Locust's own stop: running users finish their request (--stop-timeout), and the
    call is made from a greenlet of its own so that the user that hit the cap is not killed in the middle."""
    if TOTALS.stopped:
        return
    TOTALS.stopped = reason
    print(f"load test: {reason}; taking no new requests and stopping")
    if environment.runner is not None:
        gevent.spawn(environment.runner.quit)


def _percentile(values: list[float], pct: int) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(pct / 100 * len(ordered)) - 1)]


def _whole(value: float | None) -> str:
    return "n/a" if value is None else f"{value:,.0f}"


def format_summary(totals: Totals) -> str:
    """The table printed after a run: one column per model, one row per thing worth comparing."""
    names = sorted(totals.models)
    if not names:
        return ""

    def row(label: str, cell) -> tuple[str, list[str]]:
        return label, [cell(name, totals.models[name]) for name in names]

    def priced(cell):
        return lambda name, stats: cell(stats) if name in PRICING else "no price"

    problems = sorted({o for stats in totals.models.values() for o in stats.outcomes if o != "ok"})
    rows = [
        row("streams", lambda _, s: f"{sum(s.outcomes.values()):,}"),
        row("complete answers", lambda _, s: f"{s.outcomes['ok']:,}"),
    ]
    rows += [
        row(f"  {problem}", lambda _, s, p=problem: f"{s.outcomes[p]:,}" if s.outcomes[p] else "-")
        for problem in problems
    ]
    rows += [
        row("first token p50, client (ms)", lambda _, s: _whole(_percentile(s.client_ttft_ms, 50))),
        row("first token p95, client (ms)", lambda _, s: _whole(_percentile(s.client_ttft_ms, 95))),
        row("first token p50, server (ms)", lambda _, s: _whole(_percentile(s.server_ttft_ms, 50))),
        row("first token p95, server (ms)", lambda _, s: _whole(_percentile(s.server_ttft_ms, 95))),
        row("whole answer p50 (ms)", lambda _, s: _whole(_percentile(s.client_total_ms, 50))),
        row("whole answer p95 (ms)", lambda _, s: _whole(_percentile(s.client_total_ms, 95))),
        row("output tokens per answer, p50", lambda _, s: _whole(_percentile(s.output_tokens, 50))),
        row("tokens, all streams", lambda _, s: f"{s.total_tokens:,}"),
        row("  of them on failed streams", lambda _, s: f"{s.wasted_tokens:,}"),
        row("cost, all streams", priced(lambda s: f"${s.cost_usd:.4f}")),
        row(
            "cost per complete answer",
            priced(
                lambda s: f"${s.cost_usd / s.outcomes['ok']:.5f}" if s.outcomes["ok"] else "n/a"
            ),
        ),
    ]
    if any(stats.unsplit for stats in totals.models.values()):
        rows.append(row("answers with no token split", lambda _, s: f"{s.unsplit:,}"))

    label_width = max(len(label) for label, _ in rows)
    widths = [max(len(name), *(len(cells[i]) for _, cells in rows)) for i, name in enumerate(names)]
    streams = sum(sum(stats.outcomes.values()) for stats in totals.models.values())
    lines = [
        f"load test: {streams:,} /chat streams, by model",
        "  "
        + " " * label_width
        + "".join(f"  {n:>{w}}" for n, w in zip(names, widths, strict=True)),
    ]
    for label, cells in rows:
        lines.append(
            f"  {label:<{label_width}}"
            + "".join(f"  {c:>{w}}" for c, w in zip(cells, widths, strict=True))
        )
    if any(0 < stats.outcomes["ok"] < 20 for stats in totals.models.values()):
        lines.append(
            "  fewer than 20 complete answers in a column: its p95 is only the slowest few, "
            "a hint and not a figure."
        )
    if any(stats.unsplit for stats in totals.models.values()):
        lines.append("  answers with no token split are counted in tokens, and not priced.")
    if totals.stopped:
        lines.append(f"  stopped early: {totals.stopped}")
    return "\n".join(lines)


class ApiUser(HttpUser):
    """One signed-in person exercising the public application APIs."""

    wait_time = between(2, 6)  # a person reads the answer before asking again

    def on_start(self) -> None:
        creds = _credentials()
        self.client.headers.update(creds["headers"])
        self.client.cookies.update(creds["cookies"])
        self.session_id = uuid.uuid4().hex
        self.history: list[dict[str, str]] = []

    # ── helpers ──────────────────────────────────────────────────────────────

    def _post(self, path: str, body: dict, name: str, timeout: int = 200, **kw):
        """POST and classify the answer: a limit's 429 is expected, a 5xx or an error is a failure."""
        with self.client.post(
            path, json=body, name=name, timeout=timeout, catch_response=True, **kw
        ) as response:
            if response.status_code == 429:
                _answer_429(response, name)
            elif response.status_code >= 400:
                response.failure(f"{response.status_code}: {response.text[:120]}")
            return response

    # ── tasks ────────────────────────────────────────────────────────────────

    @tag("chat")
    @task(6)
    def chat(self) -> None:
        """A streamed chat turn, with the conversation so far, like the console."""
        model, question = choose(next(_chat_turns), MODELS, QUESTIONS)
        name = f"/chat{_label(model)}"
        body = {
            "question": question,
            "use_cache": False,
            "session_id": self.session_id,
            "history": self.history[-6:],
        }
        if model:
            body["model"] = model
        started = time.perf_counter()
        with self.client.post(
            "/chat", json=body, name=name, stream=True, timeout=200, catch_response=True
        ) as response:
            if response.status_code == 429:
                _answer_429(response, name)
                return
            if response.status_code >= 400:
                response.failure(f"{response.status_code}: {response.text[:120]}")
                return
            stream = read_stream(_text_lines(response))
            # Locust times a streamed response when the headers arrive; report the whole answer.
            total_ms = (time.perf_counter() - started) * 1000
            response.request_meta["response_time"] = total_ms
            problem = judge_stream(stream)
            if problem:
                response.failure(problem)
            else:
                response.success()
        client_ttft_ms = (
            (stream.first_token_at - started) * 1000 if stream.first_token_at is not None else None
        )
        if client_ttft_ms is not None:
            self.environment.events.request.fire(
                request_type="SSE",
                name=f"/chat time-to-first-token{_label(model)}",
                response_time=client_ttft_ms,
                response_length=0,
                exception=None,
                context={},
            )
        record_stream(TOTALS, model, stream, problem, client_ttft_ms, total_ms)
        reason = over_budget(TOTALS)
        if reason:
            _stop_run(self.environment, reason)
        if problem is None:
            self.history += [
                {"role": "user", "content": question},
                {"role": "assistant", "content": "".join(stream.text)[:1000]},
            ]

    @tag("agent")
    @task(2)
    def agent(self) -> None:
        model, question = choose(next(_agent_turns), MODELS, AGENT_QUESTIONS)
        body = {"question": question, "agent": "agent", "session_id": self.session_id}
        if model:
            body["model"] = model
        self._post("/chat/agent", body, f"/chat/agent{_label(model)}")

    @tag("prompt-lab")
    @task(1)
    def prompt_lab(self) -> None:
        self._post("/prompt-lab/run", random.choice(PROMPT_RUNS), "/prompt-lab/run")

    @tag("gateway")
    @task(3)
    def health(self) -> None:
        """The public check, which the gateway limits per client address."""
        with self.client.get("/health", name="/health", catch_response=True) as response:
            if response.status_code == 429:
                _answer_429(response, "/health")
            elif response.status_code != 200:
                response.failure(str(response.status_code))

    @tag("rag")
    @task(1 if INCLUDE_RAG else 0)
    def rag_query(self) -> None:
        self._post("/rag/query", {"question": "What do the documents say?"}, "/rag/query")

    @tag("judge")
    @task(1 if INCLUDE_JUDGE else 0)
    def judge(self) -> None:
        self._post(
            "/eval/judge",
            {"run_id": f"load-{uuid.uuid4().hex[:8]}", "max_results": 3},
            "/eval/judge",
            timeout=600,
        )


@events.test_start.add_listener
def _warn_without_credentials(environment, **kwargs) -> None:
    if not (COOKIE or BEARER):
        print(
            "load test: no LOAD_TEST_COOKIE or LOAD_TEST_BEARER set; fine if the server runs with "
            "AUTH_ENABLED=false, otherwise every request will be answered 401."
        )


@events.test_start.add_listener
def _start_totals(environment, **kwargs) -> None:
    global TOTALS
    TOTALS = Totals()  # a run restarted from the web UI starts from zero
    if MAX_COST_USD and not PRICING:
        print(
            "load test: LOAD_TEST_MAX_COST_USD needs LOAD_TEST_PRICING: without prices nothing is "
            "priced, and that cap is off."
        )
    unpriced = [name for name in MODELS if PRICING and name not in PRICING]
    if unpriced:
        print(
            f"load test: no price for {', '.join(unpriced)} in LOAD_TEST_PRICING; "
            "its cost is shown as 'no price' and is not counted in the cost cap."
        )
    if MAX_COST_USD or MAX_TOKENS:
        print("load test: the caps count /chat answers only (the other routes report no usage).")


@events.test_stop.add_listener
def _print_summary(environment, **kwargs) -> None:
    summary = format_summary(TOTALS)
    if summary:
        print(summary)
