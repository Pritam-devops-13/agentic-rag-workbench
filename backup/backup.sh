#!/usr/bin/env bash
# Back up the data of the Docker stack: PostgreSQL (the app's tables and MLflow's), MLflow's artifacts volume and SeaweedFS's data
# volume (the stored originals of documents). Run from anywhere; nothing is changed or deleted, and the stack keeps running except
# for SeaweedFS, which is stopped for the few seconds it takes to copy its files (so the copy is consistent).
#
#   backup/backup.sh                       -> backup/archives/<UTC timestamp>/
#   backup/backup.sh --out /mnt/disk/x     -> /mnt/disk/x/<UTC timestamp>/
#   backup/backup.sh --dry-run             -> show what would be backed up, write nothing
#
# What is NOT in a backup, on purpose: Redis (a cache and rate counters), RabbitMQ (jobs in flight are rows in PostgreSQL) and the
# monitoring data. And .env, unless you ask for it (--include-env): it holds every secret, including MLFLOW_CRYPTO_KEK_PASSPHRASE,
# without which the gateway secrets in the dump cannot be read. Keep that passphrase somewhere safe, apart from the backup.
set -Eeuo pipefail
umask 077

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$HERE")"
# shellcheck source=lib.sh
source "$HERE/lib.sh"
PROJECT="${COMPOSE_PROJECT_NAME:-ai-engineer-mlflow}"
OUT_ROOT="$HERE/archives"
ENV_FILE="$ROOT/.env"
STOP_SEAWEED=1
INCLUDE_ENV=0
DRY_RUN=0

usage() { awk 'NR==1{next} /^#/{sub(/^# ?/,""); print; next} {exit}' "${BASH_SOURCE[0]}"; exit "${1:-0}"; }
while [[ $# -gt 0 ]]; do
  case "$1" in
    --out) OUT_ROOT="${2:?--out needs a directory}"; shift 2 ;;
    --project) PROJECT="${2:?--project needs a name}"; shift 2 ;;
    --env-file) ENV_FILE="${2:?--env-file needs a path}"; shift 2 ;;
    --include-env) INCLUDE_ENV=1; shift ;;
    --no-stop-seaweedfs) STOP_SEAWEED=0; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage 0 ;;
    *) printf 'Unknown option: %s\n\n' "$1" >&2; usage 1 ;;
  esac
done

[[ "$INCLUDE_ENV" != 1 || -f "$ENV_FILE" ]] || die "--include-env given but ${ENV_FILE} does not exist."
require_docker

PG="$(container_of postgres)"
[[ -n "$PG" ]] || die "no running 'postgres' container in the Compose project '${PROJECT}'. Start the stack, or pass --project."
ART_VOL="$(volume_of mlflow_artifacts)"
SEAWEED_VOL="$(volume_of seaweedfs_data)"
SEAWEED="$(container_of seaweedfs || true)"
HELPER_IMAGE="$(docker inspect -f '{{.Config.Image}}' "$PG")" # already present, and has tar and gzip: nothing to pull

mapfile -t DATABASES < <(echo "SELECT datname FROM pg_database WHERE NOT datistemplate AND datname <> 'postgres' ORDER BY 1" \
  | in_pg 'psql -U "$POSTGRES_USER" -d postgres -At')
[[ ${#DATABASES[@]} -gt 0 ]] || die "no database found in PostgreSQL: nothing to back up."

log "project:        ${PROJECT}"
log "postgres:       ${PG:0:12}  databases: ${DATABASES[*]}"
log "mlflow volume:  ${ART_VOL:-none found}"
log "seaweedfs:      ${SEAWEED_VOL:-none found}${SEAWEED:+  (container ${SEAWEED:0:12})}"
if [[ "$DRY_RUN" == 1 ]]; then log "dry run: nothing written."; exit 0; fi

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT="${OUT_ROOT}/${STAMP}"
mkdir -p "$OUT"
chmod 700 "$OUT" "$OUT_ROOT" 2>/dev/null || true
log "writing to:     ${OUT}"

STOPPED=""
cleanup() {
  local code=$?
  if [[ -n "$STOPPED" ]]; then docker start "$STOPPED" >/dev/null 2>&1 && log "SeaweedFS started again."; fi
  if [[ $code -ne 0 ]]; then printf '\nBACKUP FAILED (exit %s). What was written is in %s: do not rely on it.\n' "$code" "$OUT" >&2; fi
}
trap cleanup EXIT

# ── PostgreSQL ───────────────────────────────────────────────────────────────
# One custom-format dump per database (a consistent snapshot of that database, taken while the app runs), and the roles apart.
log "PostgreSQL: roles"
in_pg 'pg_dumpall -U "$POSTGRES_USER" --globals-only' < /dev/null > "$OUT/globals.sql"
[[ -s "$OUT/globals.sql" ]] || die "the roles dump is empty."

: > "$OUT/.tables"
for db in "${DATABASES[@]}"; do
  log "PostgreSQL: dumping ${db}"
  in_pg 'pg_dump -U "$POSTGRES_USER" -Fc "$1"' "$db" < /dev/null > "$OUT/${db}.dump"
  entries="$(in_pg 'pg_restore --list' < "$OUT/${db}.dump" | grep -vc '^;' || true)"
  [[ "${entries:-0}" -gt 0 ]] || die "the dump of ${db} has no content (pg_restore cannot list it)."
  tables="$(echo "SELECT count(*) FROM information_schema.tables WHERE table_schema NOT IN ('pg_catalog','information_schema')" \
    | in_pg 'psql -U "$POSTGRES_USER" -d "$1" -At' "$db")"
  echo "db.${db}.tables=${tables}" >> "$OUT/.tables"
  log "              ok: ${entries} objects, ${tables} tables"
done
PG_VERSION="$(echo 'SHOW server_version' | in_pg 'psql -U "$POSTGRES_USER" -d postgres -At')"

# ── Volumes ──────────────────────────────────────────────────────────────────
tar_volume() { # volume, archive name
  docker run --rm -e HOST_UID="$(id -u)" -e HOST_GID="$(id -g)" -v "$1:/data:ro" -v "$OUT:/backup" \
    --entrypoint sh "$HELPER_IMAGE" -c 'cd /data && tar czf "/backup/$0" . && chown "$HOST_UID:$HOST_GID" "/backup/$0"' "$2"
  [[ -s "$OUT/$2" ]] || die "the archive $2 is empty."
}

ART_NOTE="not present"
if [[ -n "$ART_VOL" ]]; then
  log "MLflow artifacts: archiving"
  tar_volume "$ART_VOL" mlflow_artifacts.tar.gz
  ART_NOTE="included"
fi

SEAWEED_NOTE="not present"
if [[ -n "$SEAWEED_VOL" ]]; then
  if [[ "$STOP_SEAWEED" == 1 && -n "$SEAWEED" ]]; then
    log "SeaweedFS: stopping it for the copy (document uploads fail until it is back, a few seconds)"
    docker stop "$SEAWEED" >/dev/null
    STOPPED="$SEAWEED"
    SEAWEED_NOTE="copied while stopped (consistent)"
  else
    SEAWEED_NOTE="copied while running (may be inconsistent if documents were being written)"
    [[ -z "$SEAWEED" ]] && SEAWEED_NOTE="copied (its container was not running)"
  fi
  log "SeaweedFS: archiving"
  tar_volume "$SEAWEED_VOL" seaweedfs_data.tar.gz
  if [[ -n "$STOPPED" ]]; then docker start "$STOPPED" >/dev/null; log "SeaweedFS: started again"; STOPPED=""; fi
fi

# ── .env, only when asked ────────────────────────────────────────────────────
ENV_NOTE="not included"
if [[ "$INCLUDE_ENV" == 1 ]]; then
  cp "$ENV_FILE" "$OUT/env.copy"; chmod 600 "$OUT/env.copy"
  ENV_NOTE="INCLUDED as env.copy: it holds every secret. Treat this whole backup as a secret."
fi

# ── Manifest and checksums ───────────────────────────────────────────────────
{
  echo "created_utc=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "host=$(hostname)"
  echo "project=${PROJECT}"
  echo "postgres_server=${PG_VERSION}"
  echo "postgres_image=${HELPER_IMAGE}"
  echo "databases=${DATABASES[*]}"
  cat "$OUT/.tables"
  echo "mlflow_artifacts=${ART_NOTE}"
  echo "seaweedfs=${SEAWEED_NOTE}"
  echo "env=${ENV_NOTE}"
} > "$OUT/manifest.txt"
rm -f "$OUT/.tables"
( cd "$OUT" && find . -maxdepth 1 -type f ! -name SHA256SUMS -printf '%P\n' | sort | xargs sha256sum > SHA256SUMS )
chmod 600 "$OUT"/* 2>/dev/null || true

log "done."
echo
du -h "$OUT"/* | sed "s#${OUT}/##"
cat <<NOTE

Backup written to: ${OUT}

Before you rely on it:
  * Copy it to another machine or disk (a backup on the same disk is not a backup). It holds user data and encrypted gateway
    secrets: encrypt it for the trip, for example   gpg -c  or  age -p.
  * Keep MLFLOW_CRYPTO_KEK_PASSPHRASE (from .env) safe, apart from the backup. Without it the gateway keys cannot be read.
  * Check it:   backup/restore.sh --from "${OUT}" --check
NOTE
