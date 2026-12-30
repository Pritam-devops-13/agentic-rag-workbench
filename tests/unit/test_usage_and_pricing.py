"""Counting what a request spends (clients/usage.py) and what it costs (core/pricing.py)."""

from __future__ import annotations

import threading
from contextvars import copy_context
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

import ai_engineer_lab.core.config as config
from ai_engineer_lab.clients.usage import measure, record
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.core.pricing import ModelPrice, cost_usd, price_for

pytestmark = pytest.mark.unit

PRICES = {
    "gpt-4o": {"input_per_1k": 0.0025, "output_per_1k": 0.01},
    "local-llama32": {"input_per_1k": 0, "output_per_1k": 0},
}


def usage(prompt: int, completion: int) -> SimpleNamespace:
    return SimpleNamespace(
        prompt_tokens=prompt, completion_tokens=completion, total_tokens=prompt + completion
    )


@pytest.fixture
def priced(monkeypatch):
    settings = Settings(_env_file=None, llm_pricing=PRICES)
    monkeypatch.setattr(config, "get_settings", lambda: settings)
    return settings


# ── pricing ──────────────────────────────────────────────────────────────────


def test_a_call_is_priced_per_thousand_tokens_with_the_projects_own_formula(priced) -> None:
    assert cost_usd(priced, "gpt-4o", 1200, 300) == pytest.approx(0.0025 * 1.2 + 0.01 * 0.3)
    assert cost_usd(priced, "gpt-4o", 0, 0) == 0.0


def test_a_local_model_priced_at_zero_is_free_but_an_unlisted_one_is_unknown(priced) -> None:
    assert cost_usd(priced, "local-llama32", 5000, 5000) == 0.0
    assert cost_usd(priced, "qwen2.5:7b", 5000, 5000) is None, "unknown is not free"
    assert cost_usd(priced, None, 1, 1) is None and price_for(priced, "") is None


def test_settings_without_prices_price_nothing() -> None:
    assert cost_usd(SimpleNamespace(), "gpt-4o", 1, 1) is None
    assert cost_usd(Settings(_env_file=None), "gpt-4o", 1, 1) is None


def test_prices_come_from_one_json_setting(monkeypatch) -> None:
    monkeypatch.setenv("LLM_PRICING", '{"gpt-4o": {"input_per_1k": 0.005, "output_per_1k": 0.015}}')
    settings = Settings(_env_file=None)
    assert settings.llm_pricing == {"gpt-4o": ModelPrice(input_per_1k=0.005, output_per_1k=0.015)}


@pytest.mark.parametrize("bad", [{"input_per_1k": -1, "output_per_1k": 0}, {"input_per_1k": 1}])
def test_a_negative_or_incomplete_price_is_refused(bad) -> None:
    with pytest.raises(ValidationError):
        ModelPrice(**bad)


# ── the meter ────────────────────────────────────────────────────────────────


def test_the_meter_sums_input_and_output_and_prices_each_call_by_its_own_model(priced) -> None:
    with measure() as meter:
        record(usage(100, 50), model="local-llama32")  # e.g. the routing call
        record(usage(1000, 200), model="gpt-4o")  # the answering call

    assert (meter.input_tokens, meter.output_tokens, meter.total_tokens, meter.calls) == (
        1100,
        250,
        1350,
        2,
    )
    assert meter.total_cost_usd == pytest.approx(0.0025 + 0.002)


def test_one_unpriced_call_makes_the_whole_runs_cost_unknown(priced) -> None:
    with measure() as meter:
        record(usage(100, 50), model="qwen2.5:7b")
        record(usage(1000, 200), model="gpt-4o")

    assert meter.unpriced_calls == 1 and meter.total_cost_usd is None
    assert meter.total_tokens == 1350, "the tokens are still counted"


def test_a_provider_that_reports_no_split_leaves_the_meter_empty_instead_of_inventing_one(
    priced,
) -> None:
    with measure() as meter:
        record(SimpleNamespace(total_tokens=99), model="gpt-4o")
        record(None, model="gpt-4o")

    assert meter.calls == 0 and meter.total_tokens == 0 and meter.total_cost_usd is None


def test_recording_outside_a_measure_block_does_nothing(priced) -> None:
    record(usage(1, 1), model="gpt-4o")  # no error, no state


def test_blocks_do_not_leak_into_each_other(priced) -> None:
    with measure() as outer:
        record(usage(10, 10), model="gpt-4o")
        with measure() as inner:
            record(usage(1, 1), model="gpt-4o")
        record(usage(10, 10), model="gpt-4o")

    assert (outer.input_tokens, inner.input_tokens) == (20, 1)


def test_calls_made_on_other_threads_of_the_same_run_are_counted(priced) -> None:
    with measure() as meter:
        threads = [
            threading.Thread(
                target=copy_context().run, args=(record, usage(10, 5)), kwargs={"model": "gpt-4o"}
            )
            for _ in range(8)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    assert (meter.input_tokens, meter.output_tokens, meter.calls) == (80, 40, 8)


# ── the per-call record ──────────────────────────────────────────────────────


def test_each_call_is_kept_in_order_with_its_stage_model_tokens_and_cost(priced) -> None:
    from ai_engineer_lab.clients.usage import stage

    with measure() as meter:
        record(usage(40, 10), model="local-llama32", stage="model-routing")
        with stage("router"):
            record(usage(300, 20), model="gpt-4o")
        with stage("answer"):
            record(usage(1000, 200), model="gpt-4o")

    assert meter.detail == [
        {
            "stage": "model-routing",
            "model": "local-llama32",
            "input_tokens": 40,
            "output_tokens": 10,
            "cost_usd": 0.0,
        },
        {
            "stage": "router",
            "model": "gpt-4o",
            "input_tokens": 300,
            "output_tokens": 20,
            "cost_usd": 0.00095,
        },
        {
            "stage": "answer",
            "model": "gpt-4o",
            "input_tokens": 1000,
            "output_tokens": 200,
            "cost_usd": 0.0045,
        },
    ]
    assert meter.total_cost_usd == pytest.approx(sum(c["cost_usd"] for c in meter.detail))


def test_an_unpriced_call_has_no_cost_key_not_a_zero_one(priced) -> None:
    with measure() as meter:
        record(usage(10, 5), model="qwen2.5:7b", stage="answer")

    assert meter.detail == [
        {"stage": "answer", "model": "qwen2.5:7b", "input_tokens": 10, "output_tokens": 5}
    ]


def test_a_call_made_outside_any_node_is_marked_unknown_and_a_stage_block_does_not_leak(
    priced,
) -> None:
    from ai_engineer_lab.clients.usage import stage

    with measure() as meter:
        with stage("answer"):
            pass
        record(usage(1, 1), model="gpt-4o")

    assert meter.detail[0]["stage"] == "unknown"


def test_only_the_first_calls_are_kept_but_the_totals_count_every_one(priced) -> None:
    from ai_engineer_lab.clients.usage import MAX_CALLS

    with measure() as meter:
        for _ in range(MAX_CALLS + 5):
            record(usage(10, 5), model="gpt-4o", stage="answer")

    assert len(meter.detail) == MAX_CALLS
    assert (meter.calls, meter.input_tokens, meter.output_tokens) == (
        MAX_CALLS + 5,
        10 * (MAX_CALLS + 5),
        5 * (MAX_CALLS + 5),
    )
