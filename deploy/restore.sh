#!/usr/bin/env bash
set -euo pipefail

# Restore a CronPulse custom-format pg_dump archive into a PostgreSQL database.
#
# Usage:
#   deploy/restore.sh <dump-file> [target-database]
#
# Environment:
#   COMPOSE_FILE      Compose file to use (default: docker-compose.prod.yml)
#   COMPOSE_ENV_FILE  Optional --env-file passed to docker compose (e.g. .env.production)
#   CONFIRM_RESTORE   Must be set to "yes" to overwrite the default POSTGRES_DB database
#
# Without a target database name, the dump is restored into POSTGRES_DB from the db
# container (the destructive production recovery path). Pass a separate database
# name to rehearse a restore safely alongside the live database; it is created if
# missing. Existing objects in the target database are dropped and replaced using
# pg_restore --clean --if-exists inside a single transaction.
#
# Stop the api and worker services before restoring the live database so they do
# not write to the schema while it is being replaced (see docs/runbook.md).

if [[ $# -lt 1 || $# -gt 2 ]]; then
  echo "usage: $0 <dump-file> [target-database]" >&2
  exit 2
fi

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd "${script_dir}/.." && pwd)"

dump_file="$1"
if [[ ! -f "${dump_file}" ]]; then
  echo "error: dump file not found: ${dump_file}" >&2
  exit 1
fi
dump_file="$(cd "$(dirname "${dump_file}")" && pwd)/$(basename "${dump_file}")"

if [[ -f "${dump_file}.sha256" ]] && command -v sha256sum >/dev/null 2>&1; then
  expected="$(awk '{print $1}' "${dump_file}.sha256")"
  actual="$(sha256sum "${dump_file}" | awk '{print $1}')"
  if [[ "${expected}" != "${actual}" ]]; then
    echo "error: checksum mismatch for ${dump_file}" >&2
    exit 1
  fi
fi

compose_file="${COMPOSE_FILE:-docker-compose.prod.yml}"
case "${compose_file}" in
  /*) ;;
  *) compose_file="${repo_root}/${compose_file}" ;;
esac
if [[ ! -f "${compose_file}" ]]; then
  echo "error: Compose file not found: ${compose_file}" >&2
  exit 1
fi

compose=(docker compose -f "${compose_file}")
if [[ -n "${COMPOSE_ENV_FILE:-}" ]]; then
  env_file="${COMPOSE_ENV_FILE}"
  case "${env_file}" in
    /*) ;;
    *) env_file="${repo_root}/${env_file}" ;;
  esac
  if [[ ! -f "${env_file}" ]]; then
    echo "error: env file not found: ${env_file}" >&2
    exit 1
  fi
  compose+=(--env-file "${env_file}")
fi

# Read credentials from the db container's environment and normalize CRLF.
read -r db_user default_db < <(
  "${compose[@]}" exec -T db sh -c 'printf "%s %s\n" "$POSTGRES_USER" "$POSTGRES_DB"' | tr -d '\r'
)
if [[ -z "${db_user:-}" || -z "${default_db:-}" ]]; then
  echo "error: could not read POSTGRES_USER/POSTGRES_DB from the db service" >&2
  exit 1
fi
target_db="${2:-${default_db}}"
if [[ ! "${target_db}" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]]; then
  echo "error: invalid target database name: ${target_db}" >&2
  exit 1
fi

if [[ "${target_db}" == "${default_db}" && "${CONFIRM_RESTORE:-}" != "yes" ]]; then
  echo "Refusing to overwrite database '${default_db}' without CONFIRM_RESTORE=yes." >&2
  echo "Pass a different target database name to rehearse, or set CONFIRM_RESTORE=yes." >&2
  exit 1
fi

# Verify the dump is a readable custom-format archive before touching the database.
"${compose[@]}" exec -T db pg_restore --list < "${dump_file}" > /dev/null

exists="$(
  "${compose[@]}" exec -T db psql -U "${db_user}" -d postgres -tAc \
    "SELECT 1 FROM pg_database WHERE datname = '${target_db}'" | tr -d '[:space:]'
)"
if [[ "${exists}" != "1" ]]; then
  "${compose[@]}" exec -T db createdb -U "${db_user}" "${target_db}"
  echo "Created database: ${target_db}"
fi

"${compose[@]}" exec -T db pg_restore \
  --no-owner --no-privileges --clean --if-exists --single-transaction \
  -U "${db_user}" -d "${target_db}" < "${dump_file}"

"${compose[@]}" exec -T db psql -U "${db_user}" -d "${target_db}" -tAc \
  "SELECT version_num FROM alembic_version" | tr -d '\r' | sed 's/^/Restored schema revision: /'
echo "Restore complete: ${target_db}"
