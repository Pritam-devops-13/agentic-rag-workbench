"""Prompt templates, agent stage prompts, registry backends, seeding, and version provenance.

Modules:
- ``template``: sandboxed Jinja ``PromptTemplate``, balanced variable extraction, and ``version_key()``.
- ``registry``: process-wide backend selector (``mlflow`` or ``seed``) with thread-safe initialization.
- ``mlflow_backend``: workspace-scoped ``MlflowPromptStore``, ``MlflowBackend``, and shared workspace helpers.
- ``seed_backend``: YAML loader and ``SeedBackend`` for tests and seeding.
- ``registry_writer``: ``RegistryWriter`` base for writing/aliasing/deleting MLflow prompts in an org workspace.
- ``admin``: ``PromptAdmin`` lifecycle, preview, promotion gates (fail-closed), and request models.
- ``seeding``: idempotent bootstrap of seed prompts, release promotions, and agent snapshots.
- ``provenance``: ``prompt.<name>`` trace/eval tags, staleness checks, and score breakdowns.
"""
