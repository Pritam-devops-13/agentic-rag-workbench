from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("AI_LAB_ENV_FILE", str(Path(__file__).with_name("test.env")))

import pytest


@pytest.fixture
def sample_prompt_template() -> str:
    return "Answer the question: {question}"
