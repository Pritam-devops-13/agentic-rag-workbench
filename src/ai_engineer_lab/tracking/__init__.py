"""MLflow experiment tracking, workspace isolation, node spans, and cost projections.

Modules:
- ``workspaces``: context-variable tenant workspace switching and experiment lookup/creation.
- ``experiments``: canonical experiment names and ``org_experiment()`` context manager.
- ``node_spans``: ``traced_node()`` decorator with token attribution and configurable redaction.
- ``costs``: monthly spend projection from daily token counts.
- ``mlflow_setup``: local single-user experiment setup helper.
"""
