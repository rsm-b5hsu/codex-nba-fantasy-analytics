#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOG_DIR="$PROJECT_DIR/logs"
LOG_FILE="$LOG_DIR/daily_update.log"
LOCK_DIR="$LOG_DIR/daily_update.lock"
PYTHON_BIN="${PYTHON_BIN:-python}"

mkdir -p "$LOG_DIR"
cd "$PROJECT_DIR"

if ! mkdir "$LOCK_DIR" 2>/dev/null; then
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] Skipping daily Yahoo fantasy update: another run is in progress." >> "$LOG_FILE"
  exit 0
fi

cleanup() {
  rmdir "$LOCK_DIR" 2>/dev/null || true
}
trap cleanup EXIT

echo "[$(date '+%Y-%m-%d %H:%M:%S')] Starting daily Yahoo fantasy update..." >> "$LOG_FILE"
if "$PYTHON_BIN" run_manual.py >> "$LOG_FILE" 2>&1; then
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] Finished daily Yahoo fantasy update." >> "$LOG_FILE"
else
  status=$?
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] Daily Yahoo fantasy update failed with exit code $status." >> "$LOG_FILE"
  exit "$status"
fi
