#!/usr/bin/env bash
set -euo pipefail

# Usage:
#   ./install_daily_cron.sh            # default 08:00 every day
#   ./install_daily_cron.sh 7 30       # 07:30 every day

HOUR="${1:-8}"
MINUTE="${2:-0}"

if ! [[ "$HOUR" =~ ^[0-9]+$ ]] || ! [[ "$MINUTE" =~ ^[0-9]+$ ]]; then
  echo "Hour and minute must be integers."
  exit 1
fi
if (( HOUR < 0 || HOUR > 23 || MINUTE < 0 || MINUTE > 59 )); then
  echo "Invalid time. Hour must be 0-23 and minute 0-59."
  exit 1
fi

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_SCRIPT="$PROJECT_DIR/run_daily_once.sh"
TAG="# yahoo_fantasy_daily_update"
CRON_LINE="$MINUTE $HOUR * * * /bin/bash \"$RUN_SCRIPT\" $TAG"

CURRENT_CRON="$(crontab -l 2>/dev/null || true)"
NEW_CRON="$(printf '%s\n' "$CURRENT_CRON" | grep -v 'yahoo_fantasy_daily_update' | grep -v 'run_daily_once.sh' || true)"
{
  printf '%s\n' "$NEW_CRON"
  printf '%s\n' "$CRON_LINE"
} | awk 'NF' | crontab -

echo "Installed daily cron at $(printf '%02d:%02d' "$HOUR" "$MINUTE")."
echo "You can check with: crontab -l"
