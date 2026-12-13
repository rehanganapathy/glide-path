#!/usr/bin/env sh
set -eu

STATE_PATH="${GLIDEPATH_STATE:-state.json}"
STATE_DIR="$(dirname "$STATE_PATH")"
if [ -n "$STATE_DIR" ] && [ "$STATE_DIR" != "." ]; then
    mkdir -p "$STATE_DIR"
fi

if [ ! -f "$STATE_PATH" ] && [ -f "/etc/secrets/state.json" ]; then
    echo "Glidepath: loading seeded state from /etc/secrets/state.json -> $STATE_PATH"
    cp /etc/secrets/state.json "$STATE_PATH"
elif [ ! -f "$STATE_PATH" ] && [ -n "${GLIDEPATH_STATE_B64:-}" ]; then
    echo "Glidepath: loading seeded state from GLIDEPATH_STATE_B64 -> $STATE_PATH"
    python -c 'import base64, gzip, os, sys
raw = base64.b64decode(os.environ["GLIDEPATH_STATE_B64"])
try:
    raw = gzip.decompress(raw)
except OSError:
    pass
open(sys.argv[1], "wb").write(raw)
' "$STATE_PATH"
elif [ "${GLIDEPATH_MODE:-sim}" = "live" ] && [ "${GLIDEPATH_AUTO_SEED:-0}" = "1" ] && [ ! -f "$STATE_PATH" ]; then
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
