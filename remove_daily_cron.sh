#!/usr/bin/env bash
set -euo pipefail

CURRENT_CRON="$(crontab -l 2>/dev/null || true)"
NEW_CRON="$(printf '%s\n' "$CURRENT_CRON" | grep -v 'yahoo_fantasy_daily_update' | grep -v 'run_daily_once.sh' || true)"
printf '%s\n' "$NEW_CRON" | awk 'NF' | crontab -

echo "Removed yahoo fantasy daily cron job."
echo "You can check with: crontab -l"
