#!/bin/sh
# Safe host-side upgrade: preserve and verify a backup before replacing the container.
set -eu
ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
cd "$ROOT"
[ -f docker-compose.yml ] || { echo "docker-compose.yml missing" >&2; exit 1; }
[ -d data ] || { echo "persistent data directory missing; refusing update" >&2; exit 1; }
[ -f .env ] || { echo ".env missing; refusing update" >&2; exit 1; }
command -v docker >/dev/null 2>&1 || { echo "docker not installed" >&2; exit 1; }
mkdir -p backups
chmod 700 backups
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP="backups/xiaoan-before-update-$STAMP.tar.gz"
umask 077
tar -czf "$BACKUP" data .env
tar -tzf "$BACKUP" >/dev/null
printf 'Verified backup: %s\n' "$BACKUP"
# Never use `down -v`, delete data/, rebuild the data volume, or rewrite .env.
docker compose pull xiaoan-studio
docker compose up -d --no-deps xiaoan-studio
# Confirm the persistent bind mount remains attached after recreation.
MOUNT_SOURCE="$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/app/data"}}{{.Source}}{{end}}{{end}}' xiaoan-studio)"
[ -n "$MOUNT_SOURCE" ] || { echo "persistent /app/data mount missing after update" >&2; exit 1; }
printf 'Update completed; persistent mount: %s\n' "$MOUNT_SOURCE"
