from __future__ import annotations

import os

import pytest


pytestmark = [pytest.mark.integration, pytest.mark.llm]


def test_real_llm_tests_are_opt_in() -> None:
    if os.getenv("ENABLE_REAL_LLM_TESTS") != "true":
        pytest.skip("Set ENABLE_REAL_LLM_TESTS=true to run real LLM tests")

    assert os.getenv("AZURE_OPENAI_API_KEY"), "Missing AZURE_OPENAI_API_KEY"
