#!/usr/bin/env bash
set -euo pipefail

# Back up the CronPulse PostgreSQL database to a compressed custom-format pg_dump
# archive, verify that the archive is readable, and write a sha256 sidecar file.
#
# Usage:
#   deploy/backup.sh [output-directory]
#
# Environment:
#   COMPOSE_FILE           Compose file to use (default: docker-compose.prod.yml)
#   COMPOSE_ENV_FILE       Optional --env-file passed to docker compose (e.g. .env.production)
#   BACKUP_RETENTION_DAYS  If set to a positive integer, prune older backups in the directory
#
# The db service must be running. The archive contains account emails, alert email bodies,
# hashed session and reset tokens, and password reset emails that may still be pending
# (short-lived single-use reset links). Terminal reset bodies are scrubbed; plaintext
# passwords and heartbeat tokens are never stored. Treat backups as sensitive and store
# them encrypted off-host.

if [[ $# -gt 1 ]]; then
  echo "usage: $0 [output-directory]" >&2
  exit 2
fi

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd "${script_dir}/.." && pwd)"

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

out_dir="${1:-${repo_root}/backups}"
mkdir -p "${out_dir}"
chmod 700 "${out_dir}" 2>/dev/null || true

timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
target="${out_dir}/cronpulse-${timestamp}.dump"
if [[ -e "${target}" ]]; then
  echo "error: backup already exists: ${target}" >&2
  exit 1
fi
tmp="${target}.tmp"
trap 'rm -f "${tmp}"' EXIT

# pg_dump runs inside the db container and reads POSTGRES_USER / POSTGRES_DB from
# its environment. The archive is written to stdout and redirected on the host.
"${compose[@]}" exec -T db sh -c \
  'pg_dump --format=custom --compress=9 --no-owner --no-privileges -U "$POSTGRES_USER" -d "$POSTGRES_DB"' \
  > "${tmp}"

if [[ ! -s "${tmp}" ]]; then
  echo "error: pg_dump produced an empty archive" >&2
  exit 1
fi

# Verify the archive before publishing it.
"${compose[@]}" exec -T db pg_restore --list < "${tmp}" > /dev/null

mv "${tmp}" "${target}"
trap - EXIT
chmod 600 "${target}" 2>/dev/null || true

if command -v sha256sum >/dev/null 2>&1; then
  (cd "${out_dir}" && sha256sum "$(basename "${target}")" > "$(basename "${target}").sha256")
  chmod 600 "${target}.sha256" 2>/dev/null || true
fi

if [[ "${BACKUP_RETENTION_DAYS:-}" =~ ^[0-9]+$ ]] && (( BACKUP_RETENTION_DAYS > 0 )); then
  find "${out_dir}" -maxdepth 1 -type f \
    \( -name 'cronpulse-*.dump' -o -name 'cronpulse-*.dump.sha256' \) \
    -mtime +"${BACKUP_RETENTION_DAYS}" -delete
fi

echo "Backup written: ${target}"
