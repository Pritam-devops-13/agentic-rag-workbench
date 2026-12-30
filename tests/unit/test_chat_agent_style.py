"""POST /chat/agent with a reply style: what reaches the run, what the response and the trace say, and what is refused."""

from __future__ import annotations

import pytest
from tests.unit.test_chat_agent_version import api, ask  # noqa: F401  (the fixture and the helper of the sibling tests)

from ai_engineer_lab.api import routes as routes_module
from ai_engineer_lab.core.reply_style import PRESETS, current_reply_style

pytestmark = pytest.mark.unit


@pytest.fixture
def seen(api, monkeypatch):  # noqa: F811
    """What each run saw as the person's style, and the client to ask with."""
    styles: list = []

    def run(question, **kwargs):
        styles.append(current_reply_style())
        return {
            "final_answer": "ok",
            "trace": ["[agent] step"],
            "chain": [kwargs["requested_agent"]],
            "agent_versions": {kwargs["requested_agent"]: 1},
            "prompt_versions": {},
            "total_tokens": 0,
        }

    monkeypatch.setattr(routes_module, "run_supervisor", run)

    def builtin(question, **kwargs):
        styles.append(current_reply_style())
        return {"final_answer": "ok", "trace": [], "total_tokens": 0}

    monkeypatch.setitem(routes_module.AGENT_RUNNERS, "agent", builtin)
    return styles, api


def test_a_preset_reaches_the_run_and_the_response_and_the_trace_say_so(seen) -> None:
    styles, api = seen  # noqa: F811
    response = ask(api.as_role("member"), style="precise")

    assert response.status_code == 200
    assert styles == [PRESETS["precise"]]
    assert response.json()["style"] == "precise"
    assert any("[reply_style]" in line and "'precise'" in line for line in response.json()["trace"])
    assert {
        "tags": {"reply_style": "precise"}
    } in api.trace_updates  # told apart from what the agent was tested with


def test_no_style_leaves_the_agent_as_its_author_made_it(seen) -> None:
    styles, api = seen  # noqa: F811
    response = ask(api.as_role("member"))

    assert styles == [None]
    assert response.json()["style"] is None
    assert not any("[reply_style]" in line for line in response.json()["trace"])
    assert not any("reply_style" in str(update) for update in api.trace_updates)


def test_the_built_in_agent_gets_the_style_too(seen) -> None:
    styles, api = seen  # noqa: F811
    response = api.as_role("member").post(
        "/chat/agent", json={"question": "hi", "agent": "agent", "style": "creative"}
    )

    assert response.status_code == 200 and styles == [PRESETS["creative"]]


def test_custom_carries_the_persons_values_and_holds_the_length_to_the_cap(seen) -> None:
    styles, api = seen  # noqa: F811
    response = ask(
        api.as_role("member"), style="custom", custom={"temperature": 0.4, "max_tokens": 30000}
    )

    assert response.status_code == 200
    style = styles[0]
    assert (style.name, style.temperature) == ("custom", 0.4)
    assert style.max_tokens == 4096  # the server's cap, not the 30000 asked for


@pytest.mark.parametrize(
    "fields",
    [
        {"style": "wild"},
        {"style": "precise", "custom": {"temperature": 0.4}},
        {"custom": {"temperature": 0.4}},
        {"style": "custom", "custom": {"temperature": 3.0}},
        {"style": "custom", "custom": {"top_k": 40}},
    ],
)
def test_a_style_that_makes_no_sense_is_refused_before_anything_runs(seen, fields) -> None:
    styles, api = seen  # noqa: F811
    response = ask(api.as_role("member"), **fields)

    assert response.status_code == 422 and styles == []
