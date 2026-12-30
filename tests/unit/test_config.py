from __future__ import annotations

from ai_engineer_lab.core.config import get_settings


def test_default_settings_load() -> None:
    settings = get_settings()

    assert settings.environment
    assert settings.mlflow_tracking_uri
    assert settings.enable_real_llm_tests is False
