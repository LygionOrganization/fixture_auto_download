#!/usr/bin/env bash
set -euo pipefail
PROJECT_DIR="$(cd -- "$(dirname -- "$0")/.." && pwd)"
BROWSER="$(command -v chromium || command -v chromium-browser || true)"
if [[ -z "$BROWSER" ]]; then echo 'Chromium is not installed' >&2; exit 1; fi
for attempt in $(seq 1 120); do
  if curl --fail --silent http://127.0.0.1:8766/api/bootstrap >/dev/null; then break; fi
  sleep 1
done
# Dedicated profile keeps normal browser sessions independent.
exec "$BROWSER" --kiosk --window-size=1024,600 --force-device-scale-factor=1 \
  --no-first-run --noerrdialogs --disable-session-crashed-bubble \
  --disable-pinch --overscroll-history-navigation=0 --password-store=basic \
  --user-data-dir="${XDG_CONFIG_HOME:-$HOME/.config}/auto-download-kiosk" \
  http://127.0.0.1:8766/
