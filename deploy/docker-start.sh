#!/bin/sh
set -eu

/app/deploy/docker-entrypoint-nginx.sh

DATA_DIR="${XIAOAN_DATA_DIR:-/app/data}"
mkdir -p "$DATA_DIR"

python3 -X utf8 /app/skills/xiaoan-image/scripts/prompt_studio.py \
  --host 127.0.0.1 \
  --port 8766 \
  --data-dir "$DATA_DIR" \
  --no-browser &

exec nginx -g "daemon off;"
