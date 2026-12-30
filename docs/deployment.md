# GHCR production deployment

Merges and direct pushes to `main` run lint, compilation, frontend build, and
evaluation checks, scan the source tree, build the API, MLflow, and frontend images once,
and publish each image to GHCR under the full Git commit SHA. The production
runner then pulls that exact SHA and never builds application images locally.

The workflow is `.github/workflows/ci.yml`. Local development is unchanged:
the ordinary Compose command can continue to use `--build` without the
production overlay.

## One-time GitHub setup

1. Under **Settings > Secrets and variables > Actions**, add a repository
   secret named `PRODUCTION_ENV` containing the complete production `.env`
   file. Do not put this file in the repository. This repository-secret path
   works with GitHub Free private repositories.
2. Install a dedicated GitHub Actions runner on the deployment host and give it
   the labels `self-hosted`, `linux`, `x64`, and `production`.
3. Install Docker Engine with the Compose v2 and Buildx plugins. Allow only the
   dedicated runner account to access the Docker daemon.
4. Ensure the host has enough persistent disk for the named volumes and create
   tested backups for PostgreSQL, MLflow artifacts, and uploaded originals.

GitHub Free does not provide environments or environment secrets for private
repositories. Consequently this workflow has no GitHub environment approval
gate; a successful push to `main` deploys automatically. GitHub Pro or Team is
required to use an environment with a private repository, while required
reviewers are limited further by GitHub's plan and repository visibility rules.

The workflow's `GITHUB_TOKEN` publishes and pulls the repository's GHCR
packages. No Docker Hub account or long-lived registry password is required.
The repository Actions settings must allow workflows read/write package access.

Optional public frontend links are repository or environment variables named
`SUPPORT_URL`, `PRIVACY_URL`, `TERMS_URL`, `STATUS_URL`,
`MLFLOW_CONSOLE_URL`, `GRAFANA_CONSOLE_URL`,
`ALERTMANAGER_CONSOLE_URL`, `RABBITMQ_CONSOLE_URL`, and
`SEAWEEDFS_CONSOLE_URL`. They are public build-time values, not secrets.

## Images

For repository `OWNER/REPOSITORY` and commit `SHA`, CI publishes:

```text
ghcr.io/owner/repository-api:SHA
ghcr.io/owner/repository-mlflow:SHA
ghcr.io/owner/repository-frontend:SHA
```

The lowercase owner and repository names are calculated by the workflow. The
production overlay, `docker/docker-compose.production.yml`, replaces the local
image names with these immutable registry references. Deployment always uses
`--no-build`.

## Health checks and rollback

`scripts/deploy_ghcr.sh` records the SHA tag used by the running API container,
pulls all images for the new SHA, starts the complete overlay stack, waits for
Compose health checks, and probes the API through APISIX. If any step fails, it
prints relevant service logs and redeploys the previous SHA. The workflow still
fails after a successful rollback so GitHub clearly reports that the new
release was rejected.

The first registry deployment has no registry-tagged predecessor. If that first
deployment fails, the script reports the failure but cannot automatically roll
back to locally built images.
