from __future__ import annotations

import pytest

from ai_engineer_lab.prompts import registry


def test_list_all_returns_known_prompts() -> None:
    names = registry.list_all()
    assert "qa" in names
    assert "summarize" in names
    assert "classify" in names


def test_get_returns_prompt_template() -> None:
    prompt = registry.get("qa")
    assert prompt.name == "qa"
    assert prompt.description
    # templates are Jinja ({{ question }}); a legacy {question} file is converted on load
    assert "question" in prompt.variables
    assert "{{ question" in prompt.template


def test_get_exposes_variables() -> None:
    prompt = registry.get("summarize")
    assert set(prompt.variables) == {"style", "text"}


def test_get_raises_for_unknown_name() -> None:
    with pytest.raises(KeyError, match="not found"):
        registry.get("nonexistent_prompt_xyz")


def test_render_fills_variables() -> None:
    result = registry.render("qa", {"question": "What is MLflow?"})
    assert "What is MLflow?" in result


def test_render_leaves_a_missing_variable_empty_instead_of_raising() -> None:
    # Jinja renders a missing variable as empty text on purpose, so that a template can make a
    # variable optional ({% if context %}). A caller that needs every variable checks for them
    # itself, as src/ai_engineer_lab/api/prompt_lab_routes.py does.
    result = registry.render("summarize", {"text": "some text"})  # no 'style'

    assert "some text" in result
    assert "{{" not in result


def test_classify_prompt_has_two_variables() -> None:
    prompt = registry.get("classify")
    assert set(prompt.variables) == {"categories", "text"}
