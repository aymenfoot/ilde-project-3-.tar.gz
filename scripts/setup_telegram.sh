#!/usr/bin/env bash
# One-step Telegram setup for ILDE.
#
# Usage:
#   ./scripts/setup_telegram.sh <BOT_TOKEN> [CHAT_ID]
#
# What it does:
#   1. Writes ILDE_TELEGRAM_BOT_TOKEN (and CHAT_ID if given) into .env
#   2. If CHAT_ID is missing, reads it from Telegram getUpdates
#      (send /start to the bot first)
#   3. Sends a test message to confirm the connection
#
# For Docker Compose, run `docker compose up -d` afterwards to reload .env.
set -euo pipefail
cd "$(dirname "$0")/.."

TOKEN="${1:-}"
CHAT_ID="${2:-}"

ENV_FILE="env.txt"
touch "$ENV_FILE"

# No argument: read the token from env.txt (visible), falling back to .env.
if [ -z "$TOKEN" ]; then
  for f in "$ENV_FILE" ".env"; do
    [ -f "$f" ] || continue
    TOKEN=$(grep -E '^ILDE_TELEGRAM_BOT_TOKEN=' "$f" | head -n 1 | cut -d= -f2- | tr -d "\"' " | tr -d '\r')
    [ -n "$TOKEN" ] && break
  done
fi
if [ -z "$TOKEN" ]; then
  echo "Usage: $0 <BOT_TOKEN> [CHAT_ID]" >&2
  echo "Or open env.txt, put the token on the line ILDE_TELEGRAM_BOT_TOKEN=... and run this script again." >&2
  exit 1
fi

set_kv() {
  local key="$1" val="$2"
  if grep -q "^${key}=" "$ENV_FILE"; then
    sed -i "s#^${key}=.*#${key}=${val}#" "$ENV_FILE"
  else
    printf '%s=%s\n' "$key" "$val" >> "$ENV_FILE"
  fi
}

PY=".venv/bin/python"
if [ ! -x "$PY" ]; then
  PY="python3"
fi

set_kv "ILDE_TELEGRAM_BOT_TOKEN" "$TOKEN"

if [ -z "$CHAT_ID" ]; then
  OUT=$(ILDE_TELEGRAM_BOT_TOKEN="$TOKEN" ILDE_TELEGRAM_CHAT_ID="" "$PY" -m ilde.cli telegram-test 2>/dev/null || true)
  CHAT_ID=$(printf '%s' "$OUT" | "$PY" -c 'import sys,json
try:
    d=json.load(sys.stdin)
    chats=d.get("chats") or []
    print(chats[0]["chat_id"] if chats else "")
except Exception:
    print("")' 2>/dev/null || true)
  if [ -z "$CHAT_ID" ]; then
    echo "No chat found. Open Telegram, send /start to your bot, then run this script again." >&2
    exit 1
  fi
fi

set_kv "ILDE_TELEGRAM_CHAT_ID" "$CHAT_ID"

ILDE_TELEGRAM_BOT_TOKEN="$TOKEN" ILDE_TELEGRAM_CHAT_ID="$CHAT_ID" "$PY" -m ilde.cli telegram-test

echo
echo "Saved to $ENV_FILE: ILDE_TELEGRAM_BOT_TOKEN and ILDE_TELEGRAM_CHAT_ID=$CHAT_ID"
echo "For Docker: run 'docker compose up -d' to reload the environment."
