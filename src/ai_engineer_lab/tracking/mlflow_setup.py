from __future__ import annotations

import mlflow

from ai_engineer_lab.core.config import get_settings


def setup_experiment(experiment_name: str) -> str:
    settings = get_settings()
    mlflow.set_tracking_uri(settings.mlflow_tracking_uri)
    experiment = mlflow.set_experiment(experiment_name)
    return experiment.experiment_id


def keep_text(text: str) -> str:
    """The default ``redact`` for run logging: store the text as it is (single-user, local use)."""
    return text
