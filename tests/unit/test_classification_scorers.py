from __future__ import annotations

from ai_engineer_lab.evaluation.classification_scorers import classification_accuracy


class TestClassificationAccuracy:
    def test_matching_tool_is_correct(self) -> None:
        result = classification_accuracy("calculator", "calculator")

        assert result.correct is True
        assert "as expected" in result.explanation

    def test_mismatched_tool_is_incorrect(self) -> None:
        result = classification_accuracy("lookup", "calculator")

        assert result.correct is False
        assert "'lookup'" in result.explanation
        assert "'calculator'" in result.explanation

    def test_none_can_be_the_expected_tool(self) -> None:
        result = classification_accuracy("none", "none")

        assert result.correct is True

    def test_choosing_a_tool_when_none_was_expected_is_incorrect(self) -> None:
        result = classification_accuracy("calculator", "none")

        assert result.correct is False
