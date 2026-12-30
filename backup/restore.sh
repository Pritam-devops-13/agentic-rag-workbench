#!/usr/bin/env bash
# Restore a backup made by backup.sh into a running stack (usually a new machine, or an empty stack on this one).
#
#   backup/restore.sh --from DIR --check      verify the backup only (checksums, dumps readable): changes nothing
#   backup/restore.sh --from DIR              restore everything in it (asks first)
#   backup/restore.sh --from DIR --only postgres        or: mlflow-artifacts, seaweedfs
#   options: --yes (do not ask)  --project NAME  --force-volumes (wipe a volume that already holds files)
#
# THIS REPLACES DATA. Each database in the backup is dropped and created again, and each volume is filled from its archive.
# Before you start, on the target machine:
#   1. Use the SAME MLFLOW_CRYPTO_KEK_PASSPHRASE in .env as the machine the backup came from, or the stored gateway keys are unreadable.
#   2. Start the stack once so Compose creates the database and the volumes:  docker compose -f docker/docker-compose.mlflow.yml
#      --env-file .env up -d  (add the overlays you use, for example docker-compose.storage.yml for SeaweedFS).
# This script stops the application containers while it restores (PostgreSQL keeps running) and starts them again at the end.
# If anything fails it leaves them stopped, so nothing runs against a half-restored database.
set -Eeuo pipefail
umask 077

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"
PROJECT="${COMPOSE_PROJECT_NAME:-ai-engineer-mlflow}"
FROM=""
CHECK=0
ONLY=""
ASSUME_YES=0
FORCE_VOLUMES=0

usage() { awk 'NR==1{next} /^#/{sub(/^# ?/,""); print; next} {exit}' "${BASH_SOURCE[0]}"; exit "${1:-0}"; }
while [[ $# -gt 0 ]]; do
  case "$1" in
    --from) FROM="${2:?--from needs the backup directory}"; shift 2 ;;
    --check) CHECK=1; shift ;;
    --only) ONLY="${2:?--only needs postgres, mlflow-artifacts or seaweedfs}"; shift 2 ;;
    --project) PROJECT="${2:?--project needs a name}"; shift 2 ;;
    --yes) ASSUME_YES=1; shift ;;
    --force-volumes) FORCE_VOLUMES=1; shift ;;
    -h|--help) usage 0 ;;
    *) printf 'Unknown option: %s\n\n' "$1" >&2; usage 1 ;;
  esac
done
[[ -n "$FROM" ]] || { printf 'Say which backup: --from DIR\n\n' >&2; usage 1; }
[[ -d "$FROM" ]] || die "${FROM} is not a directory."
FROM="$(cd "$FROM" && pwd)"
case "$ONLY" in ""|postgres|mlflow-artifacts|seaweedfs) ;; *) die "--only must be postgres, mlflow-artifacts or seaweedfs." ;; esac
want() { [[ -z "$ONLY" || "$ONLY" == "$1" ]]; }

# ── 1. the backup itself ─────────────────────────────────────────────────────
[[ -f "$FROM/SHA256SUMS" && -f "$FROM/manifest.txt" ]] || die "${FROM} is not a backup made by backup.sh (no SHA256SUMS or manifest.txt)."
log "checking the files against their checksums"
( cd "$FROM" && sha256sum --check --quiet SHA256SUMS ) || die "a file in the backup does not match its checksum: it is damaged or was changed."
log "checksums ok"
echo; sed 's/^/    /' "$FROM/manifest.txt"; echo

shopt -s nullglob
DUMPS=("$FROM"/*.dump)
for dump in "${DUMPS[@]}"; do safe_name "$(basename "$dump" .dump)"; done
manifest_value() { grep -m1 "^$1=" "$FROM/manifest.txt" | cut -d= -f2-; }
HAVE_ARTIFACTS=0; [[ -f "$FROM/mlflow_artifacts.tar.gz" ]] && HAVE_ARTIFACTS=1
HAVE_SEAWEED=0;   [[ -f "$FROM/seaweedfs_data.tar.gz" ]] && HAVE_SEAWEED=1

require_docker
PG="$(container_of postgres)"
[[ -n "$PG" ]] || die "no running 'postgres' container in the Compose project '${PROJECT}'. Start the stack first (see the top of this file), or pass --project."
HELPER_IMAGE="$(docker inspect -f '{{.Config.Image}}' "$PG")"

# ── 2. --check: prove the backup can be read, change nothing ─────────────────
if want postgres; then
  for dump in "${DUMPS[@]}"; do
    entries="$(in_pg 'pg_restore --list' < "$dump" | grep -vc '^;' || true)"
    [[ "${entries:-0}" -gt 0 ]] || die "$(basename "$dump") cannot be read by pg_restore."
    log "$(basename "$dump"): readable, ${entries} objects"
  done
fi
for archive in mlflow_artifacts seaweedfs_data; do
  [[ -f "$FROM/$archive.tar.gz" ]] && { tar tzf "$FROM/$archive.tar.gz" >/dev/null || die "$archive.tar.gz is not a valid archive."; log "$archive.tar.gz: readable"; }
done
if [[ "$CHECK" == 1 ]]; then log "check passed: this backup can be restored."; exit 0; fi

# ── 3. what will be replaced, and is everything ready ────────────────────────
ART_VOL=""; SEAWEED_VOL=""
if want mlflow-artifacts && [[ "$HAVE_ARTIFACTS" == 1 ]]; then
  ART_VOL="$(volume_of mlflow_artifacts)"
  [[ -n "$ART_VOL" ]] || die "no mlflow_artifacts volume in '${PROJECT}'. Start the stack once so Compose creates it."
fi
if want seaweedfs && [[ "$HAVE_SEAWEED" == 1 ]]; then
  SEAWEED_VOL="$(volume_of seaweedfs_data)"
  [[ -n "$SEAWEED_VOL" ]] || die "no seaweedfs_data volume in '${PROJECT}'. Start the stack with the storage overlay once so Compose creates it."
fi
volume_has_files() { [[ -n "$(docker run --rm -v "$1:/data:ro" --entrypoint sh "$HELPER_IMAGE" -c 'ls -A /data | head -n1')" ]]; }
for vol in "$ART_VOL" "$SEAWEED_VOL"; do
  [[ -z "$vol" ]] && continue
  if volume_has_files "$vol" && [[ "$FORCE_VOLUMES" != 1 ]]; then
    die "volume ${vol} already holds files. Restore into an empty one, or pass --force-volumes to wipe it first."
  fi
done

echo "This will REPLACE, in the Compose project '${PROJECT}':"
if want postgres; then for dump in "${DUMPS[@]}"; do echo "  - database $(basename "$dump" .dump): dropped and created again from the backup"; done; fi
[[ -n "$ART_VOL" ]] && echo "  - volume ${ART_VOL}: filled from mlflow_artifacts.tar.gz$([[ $FORCE_VOLUMES == 1 ]] && echo ' (wiped first)')"
[[ -n "$SEAWEED_VOL" ]] && echo "  - volume ${SEAWEED_VOL}: filled from seaweedfs_data.tar.gz$([[ $FORCE_VOLUMES == 1 ]] && echo ' (wiped first)')"
echo "The application containers are stopped meanwhile. Same MLFLOW_CRYPTO_KEK_PASSPHRASE as the source? That is on you."
if [[ "$ASSUME_YES" != 1 ]]; then
  read -r -p "Type the project name (${PROJECT}) to go ahead: " answer
  [[ "$answer" == "$PROJECT" ]] || die "not confirmed: nothing was changed."
fi

# ── 4. stop the applications (PostgreSQL stays up) ───────────────────────────
mapfile -t TO_RESTART < <(docker ps -q --filter "label=com.docker.compose.project=${PROJECT}" | grep -v "^${PG:0:12}" || true)
FAILED_MESSAGE="RESTORE FAILED. The application containers were left STOPPED on purpose, so nothing runs against a half-restored database. Fix the problem and run this again."
trap 'code=$?; [[ $code -ne 0 ]] && printf "\n%s\n" "$FAILED_MESSAGE" >&2' EXIT
if [[ ${#TO_RESTART[@]} -gt 0 ]]; then
  log "stopping ${#TO_RESTART[@]} application containers"
  docker stop "${TO_RESTART[@]}" >/dev/null
fi

# ── 5. PostgreSQL ────────────────────────────────────────────────────────────
if want postgres; then
  for dump in "${DUMPS[@]}"; do
    db="$(basename "$dump" .dump)"
    log "PostgreSQL: replacing ${db}"
    echo "DROP DATABASE IF EXISTS \"${db}\" WITH (FORCE)" | in_pg 'psql -U "$POSTGRES_USER" -d postgres -v ON_ERROR_STOP=1 -q'
    echo "CREATE DATABASE \"${db}\"" | in_pg 'psql -U "$POSTGRES_USER" -d postgres -v ON_ERROR_STOP=1 -q'
    in_pg 'pg_restore -U "$POSTGRES_USER" -d "$1" --no-owner --no-acl --exit-on-error' "$db" < "$dump"
    tables="$(echo "SELECT count(*) FROM information_schema.tables WHERE table_schema NOT IN ('pg_catalog','information_schema')" \
      | in_pg 'psql -U "$POSTGRES_USER" -d "$1" -At' "$db")"
    expected="$(manifest_value "db.${db}.tables")"
    if [[ -n "$expected" && "$tables" != "$expected" ]]; then
      die "${db}: ${tables} tables after the restore, the backup had ${expected}."
    fi
    log "              ok: ${tables} tables${expected:+ (as in the backup)}"
  done
fi

# ── 6. volumes ───────────────────────────────────────────────────────────────
restore_volume() { # volume, archive name
  log "volume ${1}: restoring from ${2}"
  docker run --rm -v "$1:/data" -v "$FROM:/backup:ro" --entrypoint sh "$HELPER_IMAGE" \
    -c '[ "$1" = wipe ] && find /data -mindepth 1 -delete; cd /data && tar xzf "/backup/$0"' "$2" "$([[ $FORCE_VOLUMES == 1 ]] && echo wipe || echo keep)"
}
[[ -n "$ART_VOL" ]] && restore_volume "$ART_VOL" mlflow_artifacts.tar.gz
[[ -n "$SEAWEED_VOL" ]] && restore_volume "$SEAWEED_VOL" seaweedfs_data.tar.gz

# ── 7. start the applications again: MLflow first, then the rest ─────────────
trap - EXIT
if [[ ${#TO_RESTART[@]} -gt 0 ]]; then
  FIRST=(); REST=()
  for id in "${TO_RESTART[@]}"; do
    service="$(docker inspect -f '{{ index .Config.Labels "com.docker.compose.service" }}' "$id")"
    if [[ "$service" == "mlflow" || "$service" == "redis" ]]; then FIRST+=("$id"); else REST+=("$id"); fi
  done
  [[ ${#FIRST[@]} -gt 0 ]] && { docker start "${FIRST[@]}" >/dev/null; log "started MLflow and Redis"; }
  for _ in $(seq 1 60); do
    unhealthy=0
    for id in "${FIRST[@]}"; do
      status="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$id")"
      [[ "$status" == "healthy" || "$status" == "none" ]] || unhealthy=1
    done
    [[ "$unhealthy" == 0 ]] && break
    sleep 3
  done
  [[ ${#REST[@]} -gt 0 ]] && { docker start "${REST[@]}" >/dev/null; log "started the other ${#REST[@]} containers"; }
fi

log "done."
cat <<NOTE

Restored. Now:
  * Check it: sign in, open an old conversation, open Usage as the supervisor, ask one question on each model.
  * If the gateway cannot decrypt a key (calls fail with a decryption error), MLFLOW_CRYPTO_KEK_PASSPHRASE in .env is not the one the
    backup came from.
  * In WorkOS, register this machine's WORKOS_REDIRECT_URI if the address is new, and set AUTH_API_URL / AUTH_RETURN_URLS to match.
NOTE
