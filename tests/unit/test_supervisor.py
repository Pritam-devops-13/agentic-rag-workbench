from __future__ import annotations

import json
from contextlib import contextmanager

from ai_engineer_lab.agents.catalog import AgentDefinition
from ai_engineer_lab.agents.policy import Decision
from ai_engineer_lab.agents.spec import parse_spec
from ai_engineer_lab.clients.llm import get_llm_model, llm_sampling_kwargs
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.graphs import supervisor
from ai_engineer_lab.graphs.supervisor import build_supervisor_graph, run_supervisor

ANSWER = json.dumps({"action": "answer", "answer": "42", "confidence": "high"})


def agent(name, *, text="Be helpful.", description=None, version=1, **spec) -> AgentDefinition:
    fields = {"description": description or f"Handles {name} questions", **spec}
    return AgentDefinition(name, version, text, parse_spec(name, json.dumps(fields)))


class FakeCatalog:
    def __init__(self, *agents: AgentDefinition) -> None:
        self.agents = {a.name: a for a in agents}
        self.versions: dict[tuple[str, int], AgentDefinition] = {}

    def list(self, tenant_id=None):
        return sorted(self.agents.values(), key=lambda a: a.name)

    def get(self, name, tenant_id=None):
        if name not in self.agents:
            raise KeyError(name)
        return self.agents[name]

    def get_version(self, name, number, tenant_id=None):
        if (name, number) not in self.versions:
            raise KeyError(f"{name}:{number}")
        return self.versions[(name, number)]


class Script:
    """A fake model: answers with the next scripted reply and remembers each prompt and the model it was asked on."""

    def __init__(self, *replies: str, tokens: int = 10) -> None:
        self.replies = list(replies)
        self.prompts: list[str] = []
        self.models: list[str] = []
        self.sampling: list[dict] = []
        self.tokens = tokens

    def __call__(self, messages):
        self.prompts.append(messages[-1]["content"])
        self.models.append(get_llm_model())
        self.sampling.append(llm_sampling_kwargs())
        return self.replies.pop(0), self.tokens


def run(catalog, script, **state):
    graph = build_supervisor_graph(catalog, script)
    return graph.invoke({"user_input": "What is 6 * 7?", "trace": [], "total_tokens": 0, **state})


def handoff(agent_name, note="") -> str:
    return json.dumps({"action": "handoff", "agent": agent_name, "note": note})


def tool(name, value="") -> str:
    return json.dumps({"action": "tool", "tool": name, "input": value})


def test_a_requested_agent_answers_without_asking_the_supervisor_model() -> None:
    script = Script(ANSWER)

    final = run(FakeCatalog(agent("billing"), agent("support")), script, requested_agent="billing")

    assert final["final_answer"] == "42"
    assert final["chain"] == ["billing"] and final["agent_versions"] == {"billing": 1}
    assert len(script.prompts) == 1 and "Be helpful." in script.prompts[0]
    assert final["total_tokens"] == 10


def test_a_requested_agent_that_does_not_exist_is_not_run() -> None:
    script = Script()

    final = run(FakeCatalog(agent("billing")), script, requested_agent="nope")

    assert "not available" in final["final_answer"] and script.prompts == []


def test_an_empty_catalog_says_so() -> None:
    final = run(FakeCatalog(), Script())

    assert final["final_answer"] == "No agents are available to answer this question."


def test_a_single_agent_is_used_without_a_model_call_to_choose() -> None:
    script = Script(ANSWER)

    final = run(FakeCatalog(agent("billing")), script)

    assert final["chain"] == ["billing"] and len(script.prompts) == 1


def test_the_supervisor_model_chooses_among_the_catalog_and_sees_one_line_descriptions() -> None:
    catalog = FakeCatalog(
        agent("billing", description="Answers billing\nand invoice questions"), agent("support")
    )
    script = Script(json.dumps({"agent": "billing"}), ANSWER)

    final = run(catalog, script)

    assert final["chain"] == ["billing"]
    assert "- billing: Answers billing and invoice questions" in script.prompts[0]
    assert "- support: Handles support questions" in script.prompts[0]
    assert final["prompt_versions"]["agent_supervisor_select"] == "v1"


def test_an_invalid_choice_is_sent_back_with_the_error_and_then_accepted() -> None:
    catalog = FakeCatalog(agent("billing"), agent("support"))
    script = Script(json.dumps({"agent": "hacker"}), json.dumps({"agent": "support"}), ANSWER)

    final = run(catalog, script)

    assert final["chain"] == ["support"]
    assert "'hacker' is not one of: billing, support" in script.prompts[1]


def test_a_supervisor_that_keeps_failing_falls_back_to_the_default_agent() -> None:
    catalog = FakeCatalog(agent("billing"), agent("general-assistant"))
    script = Script("nonsense", "still nonsense", "{}", ANSWER)

    final = run(catalog, script)

    assert final["chain"] == ["general-assistant"]
    assert any("giving up after 3 attempts" in line for line in final["trace"])


def test_an_agent_uses_its_tools_and_sees_the_result_on_the_next_step() -> None:
    script = Script(tool("calculator", "6 * 7"), ANSWER)

    final = run(FakeCatalog(agent("math", tools=["calculator"])), script, requested_agent="math")

    assert final["final_answer"] == "42"
    assert "Tools you may use:" in script.prompts[0] and "- calculator:" in script.prompts[0]
    assert "- date:" not in script.prompts[0]
    assert "calculator('6 * 7') -> 42" in script.prompts[1]


def test_a_tool_the_agent_does_not_have_is_refused_and_not_run() -> None:
    script = Script(tool("calculator", "1+1"), ANSWER)

    final = run(FakeCatalog(agent("plain")), script, requested_agent="plain")

    assert final["final_answer"] == "42"
    assert "'calculator' is not one of: none; answer instead" in script.prompts[1]
    assert "Tools you may use" not in script.prompts[0]
    assert not any("used calculator" in line for line in final["trace"])


def test_the_last_step_must_answer_and_offers_no_tools() -> None:
    script = Script(tool("calculator", "1+1"), ANSWER)

    run(FakeCatalog(agent("math", tools=["calculator"], max_steps=2)), script, requested_agent="math")

    assert "answer now" not in script.prompts[0] and "Tools you may use" in script.prompts[0]
    assert "You have used all your steps, so answer now." in script.prompts[1]
    assert "Tools you may use" not in script.prompts[1]


def test_a_model_hand_off_passes_the_note_and_ends_with_the_other_agents_answer() -> None:
    catalog = FakeCatalog(
        agent("front", handoffs=["billing"], handoff_mode="model", description="Front desk"),
        agent("billing", text="You handle billing.", description="Billing specialist", version=7),
    )
    script = Script(handoff("billing", "customer asks about invoice 12"), ANSWER)

    final = run(catalog, script, requested_agent="front")

    assert final["chain"] == ["front", "billing"] and final["final_answer"] == "42"
    assert "- billing: Billing specialist" in script.prompts[0]
    assert "You handle billing." in script.prompts[1]
    assert "customer asks about invoice 12" in script.prompts[1]
    assert final["agent_versions"] == {"front": 1, "billing": 7}


def test_a_hand_off_to_an_agent_outside_the_allowed_list_is_refused() -> None:
    catalog = FakeCatalog(
        agent("front", handoffs=["billing"], handoff_mode="model"), agent("billing"), agent("secret")
    )
    script = Script(handoff("secret"), ANSWER)

    final = run(catalog, script, requested_agent="front")

    assert final["chain"] == ["front"]
    assert "'secret' is not one of: billing" in script.prompts[1]


def test_an_agent_without_a_model_hand_off_mode_is_never_offered_one() -> None:
    catalog = FakeCatalog(agent("front", handoffs=["billing"], handoff_mode="fixed"), agent("billing"))
    script = Script(handoff("billing"), ANSWER, ANSWER)

    run(catalog, script, requested_agent="front")

    assert '"action": "handoff"' not in script.prompts[0]
    assert "'billing' is not one of: none; answer instead" in script.prompts[1]


def test_an_agent_already_in_the_chain_cannot_be_handed_back_to() -> None:
    catalog = FakeCatalog(
        agent("front", handoffs=["billing"], handoff_mode="model"),
        agent("billing", handoffs=["front"], handoff_mode="model"),
    )
    script = Script(handoff("billing"), handoff("front"), ANSWER)

    final = run(catalog, script, requested_agent="front")

    assert final["chain"] == ["front", "billing"]
    assert "Other agents you may hand the question to" not in script.prompts[1]
    assert "'front' is not one of: none; answer instead" in script.prompts[2]


def test_the_chain_stops_after_the_maximum_number_of_hand_offs() -> None:
    names = ["alpha", "bravo", "charlie", "delta", "echo"]
    catalog = FakeCatalog(
        *[
            agent(name, handoffs=[names[i + 1]], handoff_mode="model") if i < 4 else agent(name)
            for i, name in enumerate(names)
        ]
    )
    script = Script(handoff("bravo"), handoff("charlie"), handoff("delta"), ANSWER)

    final = run(catalog, script, requested_agent="alpha")

    assert final["chain"] == ["alpha", "bravo", "charlie", "delta"]
    assert len(final["chain"]) - 1 == supervisor.MAX_HANDOFFS
    assert "Other agents you may hand" not in script.prompts[3]


def test_a_fixed_agent_passes_its_answer_on_and_the_next_agent_has_the_last_word() -> None:
    catalog = FakeCatalog(
        agent("draft", handoffs=["review"], handoff_mode="fixed"),
        agent("review", text="You review drafts."),
    )
    draft = json.dumps({"action": "answer", "answer": "first draft", "confidence": "low"})
    script = Script(draft, ANSWER)

    final = run(catalog, script, requested_agent="draft")

    assert final["chain"] == ["draft", "review"] and final["final_answer"] == "42"
    assert "first draft" in script.prompts[1] and "You review drafts." in script.prompts[1]


def test_a_fixed_hand_off_to_a_missing_agent_ends_with_the_agents_own_answer() -> None:
    catalog = FakeCatalog(agent("draft", handoffs=["review"], handoff_mode="fixed"))

    final = run(catalog, Script(ANSWER), requested_agent="draft")

    assert final["final_answer"] == "42" and final["chain"] == ["draft"]
    assert any("fixed hand-off to 'review' is not possible" in line for line in final["trace"])


def test_an_agent_that_keeps_failing_validation_ends_with_its_raw_text() -> None:
    script = Script("I think it is 42", "still prose", "more prose")

    final = run(FakeCatalog(agent("plain")), script, requested_agent="plain")

    assert final["final_answer"] == "more prose"
    assert "no valid JSON found" in script.prompts[1]


def test_the_token_budget_stops_the_run_before_another_model_call() -> None:
    script = Script(tool("calculator", "1+1"), tool("calculator", "2+2"), tool("calculator", "3+3"), tokens=4000)

    final = run(
        FakeCatalog(agent("math", tools=["calculator"], max_steps=10)), script, requested_agent="math"
    )

    assert final["final_answer"].startswith("Token budget exceeded")
    assert len(script.prompts) == 2


def test_an_agents_own_model_is_used_when_the_server_allows_it(monkeypatch) -> None:
    settings = get_settings().model_copy(update={"llm_endpoints": ["fast-model", "big-model"]})
    monkeypatch.setattr(supervisor, "get_settings", lambda: settings)
    catalog = FakeCatalog(
        agent("front", handoffs=["deep"], handoff_mode="model", model="fast-model"),
        agent("deep", model="big-model"),
        agent("plain"),
    )
    script = Script(handoff("deep"), ANSWER)

    run(catalog, script, requested_agent="front")

    assert script.models == ["fast-model", "big-model"]


def test_a_model_the_server_does_not_allow_is_ignored(monkeypatch) -> None:
    settings = get_settings().model_copy(update={"llm_endpoints": ["fast-model"]})
    monkeypatch.setattr(supervisor, "get_settings", lambda: settings)
    script = Script(ANSWER)

    final = run(FakeCatalog(agent("rogue", model="http://evil")), script, requested_agent="rogue")

    assert script.models == [get_llm_model()]
    assert any("unknown model endpoint" in line for line in final["trace"])


def test_an_agent_the_asker_loses_during_the_run_ends_it_politely() -> None:
    """Losing a permission is felt at the next boundary. (An agent edited or removed from the catalog mid-run is not:
    the run keeps the definition it started with; see test_execution_manifest.py.)"""
    catalog = FakeCatalog(agent("front", handoffs=["billing"], handoff_mode="model"), agent("billing"))
    revoked: set[str] = set()

    class Policy:
        def authorize_agent(self, name):
            return Decision.deny("revoked") if name in revoked else Decision.allow()

        def authorize_tool(self, agent_name, tool_name):
            return self.authorize_agent(agent_name)

    class Revoking(Script):
        def __call__(self, messages):
            reply = super().__call__(messages)
            revoked.add("billing")  # the administrator acts while the front agent is thinking
            return reply

    script = Revoking(handoff("billing"))

    final = build_supervisor_graph(catalog, script, policy=Policy()).invoke(
        {"user_input": "q", "trace": [], "total_tokens": 0, "requested_agent": "front"}
    )

    assert final["final_answer"] == "Agent 'billing' is no longer available."


def test_the_trace_is_linked_to_the_agent_the_run_starts_with(monkeypatch) -> None:
    linked: list[str] = []
    monkeypatch.setattr(supervisor, "link_trace", lambda definition: linked.append(definition.name))

    run(FakeCatalog(agent("billing"), agent("support")), Script(ANSWER), requested_agent="support")

    assert linked == ["support"]


class FakeMlflow:
    def __init__(self) -> None:
        self.params: dict = {}
        self.metrics: dict = {}
        self.texts: dict = {}
        self.started: dict = {}

    @contextmanager
    def start_run(self, **kwargs):
        self.started = kwargs
        yield

    def log_params(self, params):
        self.params.update(params)

    def log_metrics(self, metrics):
        self.metrics.update(metrics)

    def log_text(self, text, name):
        self.texts[name] = text


def test_run_supervisor_records_the_chain_versions_and_redacted_text(monkeypatch) -> None:
    fake = FakeMlflow()
    monkeypatch.setattr(supervisor, "mlflow", fake)
    catalog = FakeCatalog(
        agent("front", handoffs=["billing"], handoff_mode="model"), agent("billing", version=7)
    )

    final = run_supervisor(
        "my email is a@b.com",
        requested_agent="front",
        experiment_id="exp-1",
        redact=lambda text: text.replace("a@b.com", "<email>"),
        catalog=catalog,
        chat=Script(handoff("billing", "n"), ANSWER),
    )

    assert final["final_answer"] == "42"
    assert fake.started == {"experiment_id": "exp-1", "run_name": "supervisor-agent"}
    assert fake.params["agent_chain"] == "front,billing"
    assert fake.params["agent.billing"] == "7" and fake.params["question"] == "my email is <email>"
    assert fake.params["prompt.agent_step"] == "v2"
    assert fake.metrics["handoffs"] == 1.0 and fake.metrics["total_tokens"] == 20.0
    assert "answer.txt" in fake.texts and "trace.txt" in fake.texts


def test_a_run_that_never_ends_is_stopped_by_the_step_limit(monkeypatch) -> None:
    monkeypatch.setattr(supervisor, "mlflow", FakeMlflow())
    monkeypatch.setattr(supervisor, "RECURSION_LIMIT", 12)
    # a different input each time, so that the repeated-call guard does not end the loop first
    replies = [tool("calculator", f"{n} + 1") for n in range(200)]
    catalog = FakeCatalog(agent("math", tools=["calculator"], max_steps=10))

    final = run_supervisor(
        "q",
        requested_agent="math",
        experiment_id="e",
        catalog=catalog,
        chat=Script(*replies, tokens=0),
    )

    assert "step limit" in final["final_answer"]


def test_repeating_the_same_tool_call_skips_to_the_answer_only_prompt_with_the_result_in_it() -> None:
    # seen live: a small model repeated the call and ignored "answer now" every time it was asked
    script = Script(tool("calculator", "6 * 7"), tool("calculator", "6 * 7"), ANSWER)

    final = run(FakeCatalog(agent("math", tools=["calculator"], max_steps=6)), script, requested_agent="math")

    assert final["final_answer"] == "42"
    assert sum("used calculator" in line for line in final["trace"]) == 1
    assert not any("attempt" in line and "failed" in line for line in final["trace"])  # no retry was spent
    assert "calculator('6 * 7') -> 42" in script.prompts[2]
    assert "You have used all your steps, so answer now." in script.prompts[2]
    assert "Tools you may use" not in script.prompts[2]
    assert len(script.prompts) == 3


def test_giving_up_answers_from_an_answer_the_reply_contained() -> None:
    script = Script(*[json.dumps({"action": "think", "answer": "it is 42"})] * 3)

    final = run(FakeCatalog(agent("plain")), script, requested_agent="plain")

    assert final["final_answer"] == "it is 42"


def test_giving_up_after_a_tool_ran_answers_with_its_result_not_a_raw_action() -> None:
    script = Script(tool("calculator", "6 * 7"), *[json.dumps({"action": "think"})] * 3)

    final = run(FakeCatalog(agent("math", tools=["calculator"])), script, requested_agent="math")

    assert final["final_answer"] == "Result: calculator('6 * 7') -> 42"


def test_a_different_input_to_the_same_tool_is_a_new_call() -> None:
    script = Script(tool("calculator", "6 * 7"), tool("calculator", "1 + 1"), ANSWER)

    final = run(FakeCatalog(agent("math", tools=["calculator"], max_steps=5)), script, requested_agent="math")

    assert sum("used calculator" in line for line in final["trace"]) == 2


def test_a_tool_name_in_the_action_field_is_read_as_using_that_tool() -> None:
    # what a small model writes for "use the calculator": seen live as {"action": "calculator", ...}
    script = Script(json.dumps({"action": "calculator", "input": "365 / 7"}), ANSWER)

    final = run(FakeCatalog(agent("math", tools=["calculator"])), script, requested_agent="math")

    assert final["final_answer"] == "42"
    assert "calculator('365 / 7') -> 52.142857142857146" in script.prompts[1]
    assert not any("attempt 1 failed" in line for line in final["trace"])


def test_a_name_that_is_not_one_of_the_agents_tools_is_still_refused_and_the_message_says_what_is_allowed() -> None:
    script = Script(json.dumps({"action": "browser", "input": "x"}), ANSWER)

    run(FakeCatalog(agent("math", tools=["calculator"])), script, requested_agent="math")

    feedback = script.prompts[1]
    assert "'browser' is not valid" in feedback and "exactly one of: answer, tool" in feedback
    assert 'put its name (calculator) in "tool"' in feedback


def test_a_reply_with_no_action_at_all_is_told_what_is_allowed() -> None:
    script = Script(json.dumps({"answer": "42"}), ANSWER)

    run(FakeCatalog(agent("plain")), script, requested_agent="plain")

    assert "None is not valid" in script.prompts[1] and "exactly one of: answer" in script.prompts[1]
    assert "To use a tool" not in script.prompts[1]


def test_the_step_prompt_shows_the_tool_call_shape_and_says_the_action_is_never_a_tool_name() -> None:
    script = Script(ANSWER)

    run(FakeCatalog(agent("math", tools=["calculator"])), script, requested_agent="math")

    prompt = script.prompts[0]
    assert 'Example of using a tool: {"action": "tool", "tool": "calculator", "input": "365 / 7"}' in prompt
    assert 'never the name of a tool or an agent' in prompt
    assert "never guess a calculated or looked-up value" in prompt


def test_an_agent_without_tools_gets_neither_the_example_nor_the_tool_rule() -> None:
    script = Script(ANSWER)

    run(FakeCatalog(agent("plain")), script, requested_agent="plain")

    assert "Example of using a tool" not in script.prompts[0]
    assert "never guess a calculated" not in script.prompts[0]


def test_a_pinned_version_runs_for_the_requested_agent_while_production_stays_the_default() -> None:
    catalog = FakeCatalog(agent("billing", text="production text"))
    catalog.versions[("billing", 2)] = agent("billing", text="staged text", version=2)
    script = Script(ANSWER)

    final = run(catalog, script, requested_agent="billing", pinned_version=2)

    assert "staged text" in script.prompts[0] and "production text" not in script.prompts[0]
    assert final["agent_versions"] == {"billing": 2}
    assert any("pinned to version 2" in line for line in final["trace"])


def test_the_trace_is_linked_to_the_pinned_version_not_to_production(monkeypatch) -> None:
    linked: list[tuple[str, int]] = []
    monkeypatch.setattr(supervisor, "link_trace", lambda d: linked.append((d.name, d.version)))
    catalog = FakeCatalog(agent("billing"))
    catalog.versions[("billing", 2)] = agent("billing", version=2)

    run(catalog, Script(ANSWER), requested_agent="billing", pinned_version=2)

    assert linked == [("billing", 2)]


def test_an_agent_handed_off_to_runs_its_production_version() -> None:
    catalog = FakeCatalog(
        agent("front", handoffs=["billing"], handoff_mode="model"), agent("billing", text="billing production")
    )
    catalog.versions[("front", 2)] = agent("front", handoffs=["billing"], handoff_mode="model", version=2)
    catalog.versions[("billing", 2)] = agent("billing", text="billing staged", version=2)
    script = Script(handoff("billing"), ANSWER)

    final = run(catalog, script, requested_agent="front", pinned_version=2)

    assert "billing production" in script.prompts[1] and "billing staged" not in script.prompts[1]
    assert final["agent_versions"] == {"front": 2, "billing": 1}


def test_a_pinned_version_that_is_gone_ends_the_run_without_a_model_call() -> None:
    script = Script()

    final = run(FakeCatalog(agent("billing")), script, requested_agent="billing", pinned_version=9)

    assert final["final_answer"] == "Agent 'billing' version 9 is not available." and script.prompts == []


def test_an_agents_generation_settings_reach_its_model_calls_and_stop_at_the_next_agent() -> None:
    script = Script(handoff("support"), ANSWER)
    catalog = FakeCatalog(
        agent("billing", handoffs=["support"], handoff_mode="model", max_tokens=300, top_p=0.9, temperature=0.4),
        agent("support"),
    )

    run(catalog, script, requested_agent="billing")

    assert script.sampling == [
        {"temperature": 0.4, "max_tokens": 300, "top_p": 0.9},  # billing's step
        {"temperature": 0},  # support set nothing: today's behaviour
    ]

