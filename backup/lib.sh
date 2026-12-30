# Shared by backup.sh and restore.sh (sourced, never run on its own).

log() { printf '%s  %s\n' "$(date -u +%H:%M:%S)" "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

require_docker() {
  command -v docker >/dev/null || die "docker is not installed (or not available in this shell)."
  docker info >/dev/null 2>&1 || die "cannot talk to Docker. Is it running, and is WSL integration on?"
}

# The running container, or the volume, of one Compose service/volume in the project. Found by label, so it does not matter which
# overlay files the stack was started with.
container_of() {
  docker ps -q --filter "label=com.docker.compose.project=${PROJECT}" \
    --filter "label=com.docker.compose.service=$1" | head -n1
}
volume_of() {
  docker volume ls -q --filter "label=com.docker.compose.project=${PROJECT}" \
    --filter "label=com.docker.compose.volume=$1" | head -n1
}

# Run a shell snippet inside the Postgres container ($PG), as the database user, with the password it already has: the password never
# passes through these scripts. The snippet can use $POSTGRES_USER and "$1", "$2"... (the extra arguments); stdin is passed on.
# docker exec -i forwards the caller's stdin, so a command that reads none must be given < /dev/null.
in_pg() {
  local snippet="$1"; shift
  docker exec -i "$PG" sh -c "export PGPASSWORD=\"\$POSTGRES_PASSWORD\"; ${snippet}" sh "$@"
}

# A database name is used in SQL: only plain names are accepted.
safe_name() { [[ "$1" =~ ^[A-Za-z0-9_]+$ ]] || die "refusing the database name '$1' (only letters, digits and _ are allowed)."; }
