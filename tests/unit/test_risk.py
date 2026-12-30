from __future__ import annotations

from ai_engineer_lab.graphs.risk import AUTO_APPROVE_LEVELS, assess_risk


class TestAssessRisk:
    def test_benign_action_is_low_risk(self) -> None:
        result = assess_risk("Summarize this document for me")

        assert result.level == "low"
        assert result.categories == []
        assert result.level in AUTO_APPROVE_LEVELS

    def test_destructive_action_is_high_risk(self) -> None:
        result = assess_risk("Delete the staging database")

        assert result.level == "high"
        assert "destructive" in result.categories
        assert result.level not in AUTO_APPROVE_LEVELS

    def test_financial_action_is_high_risk(self) -> None:
        result = assess_risk("Transfer $500 to the vendor account")

        assert result.level == "high"
        assert "financial" in result.categories

    def test_external_communication_is_high_risk(self) -> None:
        result = assess_risk("Send the proposed response to the customer")

        assert result.level == "high"
        assert "external_communication" in result.categories

    def test_production_systems_is_high_risk(self) -> None:
        result = assess_risk("Restart the production deploy")

        assert result.level == "high"
        assert "production_systems" in result.categories

    def test_data_modification_without_high_risk_terms_is_medium(self) -> None:
        result = assess_risk("Update the ticket status")

        assert result.level == "medium"
        assert "data_modification" in result.categories

    def test_high_risk_pattern_wins_over_medium(self) -> None:
        # Contains both "update" (medium) and "delete" (high) — high must win.
        result = assess_risk("Update and then delete the record")

        assert result.level == "high"

    def test_explanation_is_populated_on_match(self) -> None:
        result = assess_risk("Delete everything")

        assert "high-risk pattern" in result.explanation
        assert "destructive" in result.explanation

    def test_explanation_when_nothing_matched(self) -> None:
        result = assess_risk("Look up today's date")

        assert result.explanation == "no risk patterns matched"
