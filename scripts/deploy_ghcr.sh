#!/usr/bin/env bash
set -Eeuo pipefail

: "${IMAGE_PREFIX:?Set IMAGE_PREFIX, for example ghcr.io/acme/mlflow-langgraph}"
: "${IMAGE_TAG:?Set IMAGE_TAG to the full Git commit SHA}"
: "${DEPLOY_ENV_FILE:?Set DEPLOY_ENV_FILE to the production env-file path}"

if [[ ! "$IMAGE_TAG" =~ ^[0-9a-f]{40}$ ]]; then
  echo "IMAGE_TAG must be a full 40-character lowercase Git SHA" >&2
  exit 2
fi
if [[ ! -f "$DEPLOY_ENV_FILE" ]]; then
  echo "deployment env file does not exist: $DEPLOY_ENV_FILE" >&2
  exit 2
fi

project="${COMPOSE_PROJECT_NAME:-ai-engineer-mlflow}"
compose=(
  docker compose
  --project-name "$project"
  -f docker/docker-compose.mlflow.yml
  -f docker/docker-compose.monitoring.yml
  -f docker/docker-compose.messaging.yml
  -f docker/docker-compose.messaging-monitoring.yml
  -f docker/docker-compose.storage.yml
  -f docker/docker-compose.storage-messaging.yml
  -f docker/docker-compose.folder-watch.yml
  -f docker/docker-compose.folder-watch-monitoring.yml
  -f docker/docker-compose.production.yml
  --env-file "$DEPLOY_ENV_FILE"
)

target_tag="$IMAGE_TAG"
previous_tag=""
current_id="$("${compose[@]}" ps -q api 2>/dev/null || true)"
if [[ -n "$current_id" ]]; then
  current_image="$(docker inspect --format '{{.Config.Image}}' "$current_id")"
  case "$current_image" in
    "$IMAGE_PREFIX-api:"*) previous_tag="${current_image#"$IMAGE_PREFIX-api:"}" ;;
  esac
fi

deploy_tag() {
  local tag="$1"
  echo "Deploying registry images tagged $tag"
  IMAGE_TAG="$tag" "${compose[@]}" pull || return 1
  IMAGE_TAG="$tag" "${compose[@]}" up \
    --detach \
    --no-build \
    --wait \
    --wait-timeout 360 || return 1
  IMAGE_TAG="$tag" "${compose[@]}" exec -T api python -c \
    "import urllib.request; urllib.request.urlopen('http://apisix:9080/health', timeout=15)" || return 1
}

if deploy_tag "$target_tag"; then
  echo "Deployment healthy: $target_tag"
  exit 0
fi

echo "Deployment failed for $target_tag" >&2
IMAGE_TAG="$target_tag" "${compose[@]}" ps --all >&2 || true
IMAGE_TAG="$target_tag" "${compose[@]}" logs --tail=100 app-init api api-2 ui mlflow apisix >&2 || true

if [[ "$previous_tag" =~ ^[0-9a-f]{40}$ && "$previous_tag" != "$target_tag" ]]; then
  echo "Rolling back to $previous_tag" >&2
  if deploy_tag "$previous_tag"; then
    echo "Rollback healthy: $previous_tag" >&2
  else
    echo "Rollback also failed; manual intervention is required" >&2
  fi
else
  echo "No previous registry SHA tag is available for automatic rollback" >&2
fi
exit 1
