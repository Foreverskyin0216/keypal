#!/usr/bin/env bash
#
# Restart the Keypal LINE bot under guardian.
#
# Usage: restart.sh [channel]
#
# Keeps .env, the virtualenv, sessions, and logs intact. The guardian process
# owns the bot process and will start it again immediately.

set -euo pipefail

CHANNEL="${1:-line}"
PID_DIR="${HOME}/.keypal/pids"
LOG_DIR="${HOME}/logs/keypal"
GUARDIAN="${HOME}/.keypal/scripts/guardian.sh"

if [[ ! -x "${GUARDIAN}" ]]; then
  echo "guardian not found or not executable: ${GUARDIAN}" >&2
  exit 1
fi

mkdir -p "${PID_DIR}" "${LOG_DIR}"

# Stop the current guardian and bot. The guardian's own startup also kills
# leftovers, but stopping explicitly avoids two guardians racing each other.
pkill -f "guardian.sh --channel ${CHANNEL}" 2>/dev/null || true
pkill -f "python.*keypal --channel ${CHANNEL}" 2>/dev/null || true
sleep 2
pkill -9 -f "guardian.sh --channel ${CHANNEL}" 2>/dev/null || true
pkill -9 -f "python.*keypal --channel ${CHANNEL}" 2>/dev/null || true

export PATH="${HOME}/.local/bin:${PATH}"
nohup "${GUARDIAN}" --channel "${CHANNEL}" > "${LOG_DIR}/guardian.log" 2>&1 &
echo $! > "${PID_DIR}/guardian.pid"

echo "Started guardian for channel=${CHANNEL} (PID $(cat "${PID_DIR}/guardian.pid"))"
