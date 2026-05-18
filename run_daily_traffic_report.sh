#!/usr/bin/env bash
set -euo pipefail

WORKSPACE_DIR="/home/vboxuser/.openclaw/workspace"
cd "$WORKSPACE_DIR"

# Load Telegram credentials if MiKo configured them in the shell or a local env file.
if [[ -f "$HOME/.bashrc" ]]; then
  set +u
  source "$HOME/.bashrc"
  set -u
fi

if [[ -f "$WORKSPACE_DIR/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$WORKSPACE_DIR/.env"
  set +a
fi

python3 traffic_evaluator.py \
  --data-dir data \
  --output reports/daily_report.md \
  --pdf-output reports/daily_report.pdf \
  --telegram-pdf reports/daily_report.pdf \
  --telegram-caption "Traffic Performance Agent - Daily Report"
