#!/usr/bin/env bash
#
# create-schedule.sh — Create a scheduled task via crontab
#
# Usage:
#   create-schedule.sh <name> <cron-expr> <script-path> [description]
#
# Arguments:
#   name          Task name (e.g. "check-pr")
#   cron-expr     Cron expression (e.g. "0 9 * * *" for daily 9am)
#   script-path   Path to the script to execute
#   description   Optional human-readable description of what the task does
#
# Watchdog is automatically enabled for all schedules.
# On failure, a Telegram notification is sent via watchdog.sh.
# To disable: set KEYPAL_NO_WATCHDOG=1 before calling this script.
#
# Output: JSON with status and details
#

set -euo pipefail

NAME="${1:?Usage: create-schedule.sh <name> <cron-expr> <script-path> [description]}"
CRON="${2:?Usage: create-schedule.sh <name> <cron-expr> <script-path> [description]}"
SCRIPT="${3:?Usage: create-schedule.sh <name> <cron-expr> <script-path> [description]}"
DESC="${4:-}"

REGISTRY="${HOME}/schedules/registry.json"
LOG_DIR="${HOME}/schedules/logs"
CRON_TAG="# keypal:${NAME}"
WATCHDOG="${HOME}/.claude/scripts/watchdog.sh"

result() {
  jq -n \
    --arg status "$1" \
    --arg name "$NAME" \
    --arg message "$2" \
    --arg cron "$CRON" \
    --arg script "$SCRIPT" \
    --arg description "$DESC" \
    '{status: $status, name: $name, message: $message, cron: $cron, script: $script, description: $description}'
  [ "$1" = "ok" ] && exit 0 || exit 1
}

# Ensure directories
mkdir -p "$(dirname "$REGISTRY")" "$LOG_DIR"
[ -f "$REGISTRY" ] || echo '{}' > "$REGISTRY"

# Resolve script to absolute path
SCRIPT="$(cd "$(dirname "$SCRIPT")" && pwd)/$(basename "$SCRIPT")"

# Ensure script exists and is executable
[ -f "$SCRIPT" ] || result "error" "Script not found: $SCRIPT"
chmod +x "$SCRIPT"

# Check if name already exists
EXISTS=$(jq -r --arg n "$NAME" '.[$n] // null' "$REGISTRY")
if [ "$EXISTS" != "null" ]; then
  result "error" "Schedule '$NAME' already exists. Use update-schedule.sh to modify."
fi

# Build cron command — wrap with watchdog unless opted out
LOG_FILE="${LOG_DIR}/${NAME}.log"

if [ "${KEYPAL_NO_WATCHDOG:-}" = "1" ] || [ ! -x "$WATCHDOG" ]; then
  CRON_CMD="${SCRIPT}"
else
  CRON_CMD="${WATCHDOG} --name ${NAME} --notify ${SCRIPT}"
fi

CRON_LINE="${CRON} ${CRON_CMD} >> ${LOG_FILE} 2>&1 ${CRON_TAG}"

# Append to crontab (preserve existing entries)
(crontab -l 2>/dev/null || true; echo "$CRON_LINE") | crontab -

# Register in registry
UPDATED=$(jq --arg n "$NAME" --arg c "$CRON" --arg s "$SCRIPT" --arg d "$DESC" '
  .[$n] = {cron: $c, script: $s, description: $d, status: "active", created_at: (now | todate)}
' "$REGISTRY")
echo "$UPDATED" > "$REGISTRY"

result "ok" "Schedule '$NAME' created (${CRON}) with watchdog" "$CRON" "$SCRIPT"
