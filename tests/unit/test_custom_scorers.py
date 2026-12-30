from __future__ import annotations


from ai_engineer_lab.evaluation.custom_scorers import (
    factuality_score,
    relevance_score,
    combined_score,
    _tokenize,
    _jaccard_similarity,
    _keyword_overlap,
)


class TestTokenize:
    def test_tokenize_basic(self) -> None:
        tokens = _tokenize("Hello World")
        assert "hello" in tokens
        assert "world" in tokens

    def test_tokenize_removes_punctuation(self) -> None:
        tokens = _tokenize("Hello, World!")
        assert "hello" in tokens
        assert "world" in tokens
        assert "," not in tokens

    def test_tokenize_lowercase(self) -> None:
        tokens = _tokenize("HELLO WORLD")
        assert "hello" in tokens
        assert "HELLO" not in tokens


class TestJaccardSimilarity:
    def test_identical_texts(self) -> None:
        score = _jaccard_similarity("hello world", "hello world")
        assert score == 1.0

    def test_completely_different_texts(self) -> None:
        score = _jaccard_similarity("hello world", "foo bar")
        assert score == 0.0

    def test_partial_overlap(self) -> None:
        score = _jaccard_similarity("hello world foo", "hello world bar")
        # Intersection: {hello, world} = 2
        # Union: {hello, world, foo, bar} = 4
        # Score: 2/4 = 0.5
        assert score == 0.5

    def test_empty_text(self) -> None:
        score = _jaccard_similarity("hello", "")
        assert score == 0.0


class TestKeywordOverlap:
    def test_all_keywords_present(self) -> None:
        keywords = {"hello", "world"}
        overlap = _keyword_overlap("hello world foo bar", keywords)
        assert overlap == 1.0

    def test_no_keywords_present(self) -> None:
        keywords = {"hello", "world"}
        overlap = _keyword_overlap("foo bar baz", keywords)
        assert overlap == 0.0

    def test_partial_keywords(self) -> None:
        keywords = {"hello", "world"}
        overlap = _keyword_overlap("hello foo bar", keywords)
        assert overlap == 0.5

    def test_empty_keywords(self) -> None:
        overlap = _keyword_overlap("hello world", set())
        assert overlap == 0.0


class TestFactualityScore:
    def test_identical_response_and_expected(self) -> None:
        response = "MLflow is an open-source platform"
        expected = "MLflow is an open-source platform"
        score = factuality_score(response, expected)
        assert score.score == 1.0

    def test_completely_different_response(self) -> None:
        response = "foo bar baz"
        expected = "hello world test"
        score = factuality_score(response, expected)
        assert score.score == 0.0

    def test_partial_overlap(self) -> None:
        response = "MLflow is a platform"
        expected = "MLflow is an open-source platform"
        score = factuality_score(response, expected)
        # Intersection: {mlflow, is, a, platform} vs {mlflow, is, an, open, source, platform}
        # Both have: mlflow, is, platform = 3
        # Union: mlflow, is, a, an, open, source, platform = 7
        # Score: 3/7 ≈ 0.43
        assert 0.4 < score.score < 0.5

    def test_score_has_explanation(self) -> None:
        score = factuality_score("hello world", "hello world")
        assert score.explanation
        assert "tokens" in score.explanation.lower()

    def test_empty_response(self) -> None:
        score = factuality_score("", "hello world")
        assert score.score == 0.0


class TestRelevanceScore:
    def test_response_contains_question_keywords(self) -> None:
        question = "What is MLflow?"
        response = "MLflow is an open-source platform"
        score = relevance_score(response, question)
        # Keywords from question: what, mlflow (len >= 3)
        # Response contains: mlflow
        assert score.score > 0.0

    def test_response_missing_keywords(self) -> None:
        question = "What is MLflow?"
        response = "This is about something else"
        score = relevance_score(response, question)
        assert score.score == 0.0

    def test_score_has_explanation(self) -> None:
        score = relevance_score("MLflow is great", "What is MLflow?")
        assert score.explanation
        assert "keywords" in score.explanation.lower()

    def test_keyword_filtering(self) -> None:
        # Short words should be filtered out
        question = "What is it?"  # "it" is too short
        response = "it is something"
        score = relevance_score(response, question, min_keyword_length=3)
        # Only "what" is >= 3 chars
        assert score.keywords_total == 1

    def test_exact_keyword_match(self) -> None:
        question = "What is machine learning?"
        response = "Machine learning is amazing"
        score = relevance_score(response, question)
        # Keywords: what, machine, learning (len >= 3)
        # Response has: machine, learning
        assert score.score >= 0.5


class TestCombinedScore:
    def test_perfect_response(self) -> None:
        question = "What is MLflow?"
        response = "MLflow is an open-source platform"
        expected = "MLflow is an open-source platform"
        score = combined_score(response, question, expected)
        assert score.factuality > 0.2
        assert score.relevance > 0.0
        assert score.combined > 0.0

    def test_combined_uses_weights(self) -> None:
        question = "What is MLflow?"
        response = "MLflow"
        expected = "MLflow is an open-source platform"

        # High factuality weight
        score_fact_heavy = combined_score(
            response, question, expected,
            factuality_weight=0.9,
            relevance_weight=0.1,
        )

        # High relevance weight
        score_relev_heavy = combined_score(
            response, question, expected,
            factuality_weight=0.1,
            relevance_weight=0.9,
        )

        # They should be different
        assert score_fact_heavy.combined != score_relev_heavy.combined

    def test_combined_has_explanation(self) -> None:
        score = combined_score(
            "MLflow test",
            "What is MLflow?",
            "MLflow is a platform",
        )
        assert score.explanation
        assert "Factuality" in score.explanation


class TestRealWorldExamples:
    def test_good_response(self) -> None:
        """Test a good, accurate, relevant response."""
        question = "What is MLflow?"
        response = "MLflow is an open-source platform for managing the ML lifecycle"
        expected = "MLflow is an open-source platform for managing ML experimentation"

        fact = factuality_score(response, expected)
        relev = relevance_score(response, question)

        assert fact.score >= 0.4  # Good factual overlap
        assert relev.score > 0.0  # Relevant to MLflow

    def test_partially_correct_response(self) -> None:
        """Test a response that's correct but only partially relevant."""
        question = "What is MLflow?"
        response = "Machine learning is used in AI"
        expected = "MLflow is a platform"

        fact = factuality_score(response, expected)
        relev = relevance_score(response, question)

        assert fact.score < 0.5  # Low factual overlap
        assert relev.score == 0.0  # Not relevant to MLflow

    def test_hedged_response(self) -> None:
        """Test a hedged response that's technically relevant but uncertain."""
        question = "How does LangGraph work?"
        response = "I think LangGraph might work with nodes and edges maybe"
        expected = "LangGraph is a graph-based framework for building agentic workflows"

        fact = factuality_score(response, expected)
        relev = relevance_score(response, question)

        assert fact.score > 0.0  # Some overlap (LangGraph, nodes, edges)
        assert relev.score > 0.0  # Mentions key terms
