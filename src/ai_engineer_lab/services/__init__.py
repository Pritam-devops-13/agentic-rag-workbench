"""Operational CLI services for environment bootstrapping and dependency health checks.

Modules:
- ``bootstrap``: idempotent setup for database schemas, MLflow Gateway endpoints, prompt seeds, and QA datasets.
- ``doctor``: secret-safe connectivity checks for PostgreSQL/pgvector, Redis, MLflow, Ollama, and optional LLM smoke run.
"""
