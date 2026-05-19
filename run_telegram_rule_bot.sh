#!/usr/bin/env bash
set -euo pipefail

WORKSPACE_DIR="/home/vboxuser/.openclaw/workspace"
cd "$WORKSPACE_DIR"

python3 telegram_rule_bot.py \
  --data-dir data \
  --state reports/telegram_rule_bot_state.json \
  --env "$WORKSPACE_DIR/.env"
