#!/usr/bin/env sh
set -eu

STATE_PATH="${GLIDEPATH_STATE:-state.json}"
STATE_DIR="$(dirname "$STATE_PATH")"
if [ -n "$STATE_DIR" ] && [ "$STATE_DIR" != "." ]; then
    mkdir -p "$STATE_DIR"
fi

if [ "${GLIDEPATH_MODE:-sim}" = "live" ] && [ "${GLIDEPATH_AUTO_SEED:-0}" = "1" ] && [ ! -f "$STATE_PATH" ]; then
    echo "Glidepath: no state file at $STATE_PATH; seeding Stripe sandbox..."
    python scripts/seed_live.py
fi

exec uvicorn glidepath.app:app \
    --host 0.0.0.0 \
    --port "${PORT:-8000}" \
    --workers 1 \
    --proxy-headers \
    --forwarded-allow-ips='*' \
    --timeout-keep-alive 120
