# Contributing

Read [README.md](README.md) and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). No license has been selected; resolve licensing with the owner before redistribution or substantial external contributions.

Use Python 3.11–3.13 and uv. From the repository root:

```bash
uv sync --frozen --extra dev
uv run ruff check src apps scripts tests experiments --select F
uv run pytest tests/unit
uv run python scripts/eval_gate.py
```

Frontend development uses Node.js 22 and the locked npm dependency graph:

```bash
cd frontend
npm ci
npm run lint
npm run typecheck
npm test
npm run build
```

`pyproject.toml` is the dependency source of truth. After intentionally changing dependencies, run `uv lock` and include the lockfile in the pull request. Keep the MLflow client/server versions compatible. `requirements.txt` is only a pip compatibility entry point; it is not a second dependency list.

Unit tests use `tests/test.env`, never the developer's `.env`. They must not consume live tokens or write to developer databases. Integration tests use disposable services and opt-in flags; follow [docs/SETUP.md](docs/SETUP.md#tests). Never run chaos tests against a shared or valuable stack. Format new or substantially edited Python with Ruff. CI checks Python imports and tests plus frontend linting, types, component tests, production compilation and credential-free Compose validation.

Add frontend pages under `frontend/src/app/app/`, feature behavior under `frontend/src/features/`, shared controls under `frontend/src/components/`, and backend request types in `frontend/src/lib/types.ts`. Use the shared API client so browser sessions receive consistent CSRF and error handling. Keep server-only environment variables free of the `NEXT_PUBLIC_` prefix.

Put runtime code under `src/ai_engineer_lab` by responsibility. Keep SQL with its schema owner; append checksum-verified background-job migrations rather than editing applied migrations. Preserve HTTP and job contracts or document migrations explicitly. Add behavior tests for meaningful changes and keep infrastructure health checks bounded.

Submit a focused branch and pull request describing the problem, resulting behavior and validation. Include documentation when commands, configuration or service behavior change. Do not add local state, credentials, generated model outputs or personal datasets. Run `git diff --check` and inspect the staged diff before committing.
