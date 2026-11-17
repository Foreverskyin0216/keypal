#!/usr/bin/env bash
#
# init.sh — Pre-flight check before running the Keypal bot
#
# Creates symlinks from ~/.keypal/ to the repo and ensures the runtime
# directories and registry files exist.
#
# Usage:
#   scripts/init.sh           (from repo root)
#   ~/.keypal/scripts/init.sh (via symlink)
#
# Output: JSON summary of checks performed
#

set -euo pipefail

# Resolve repo root (follow symlinks)
SCRIPT_PATH="$(cd "$(dirname "$0")" && pwd -P)"
# If running from ~/.keypal/scripts/ (symlink), resolve to repo
if [ -L "${SCRIPT_PATH}/init.sh" ] 2>/dev/null; then
  REPO_DIR="$(cd "$(dirname "$(readlink "${SCRIPT_PATH}/init.sh")")" && cd .. && pwd)"
else
  REPO_DIR="$(cd "${SCRIPT_PATH}/.." && pwd)"
fi

KEYPAL_DIR="${HOME}/.keypal"
SCRIPTS_DIR="${KEYPAL_DIR}/scripts"
REPO_SCRIPTS="${REPO_DIR}/scripts"

ERRORS=()
FIXES=()

log_fix() { FIXES+=("$1"); }
log_error() { ERRORS+=("$1"); }

# ---------------------------------------------------------------------------
# 1. Symlink repo scripts → ~/.keypal/scripts/
# ---------------------------------------------------------------------------

if [ -d "$REPO_SCRIPTS" ]; then
  mkdir -p "$SCRIPTS_DIR"
  for script in "${REPO_SCRIPTS}"/*.sh; do
    [ -f "$script" ] || continue
    base="$(basename "$script")"
    target="${SCRIPTS_DIR}/${base}"
    if [ ! -e "$target" ]; then
      ln -sf "$script" "$target"
      log_fix "Linked script: ${base}"
    elif [ ! -L "$target" ]; then
      # Existing non-symlink file — replace with symlink
      ln -sf "$script" "$target"
      log_fix "Re-linked script: ${base}"
    fi
  done
fi

# ---------------------------------------------------------------------------
# 2. Scripts are executable
# ---------------------------------------------------------------------------

for script in "${SCRIPTS_DIR}"/*.sh; do
  [ -f "$script" ] || continue
  # Resolve symlink to check actual file
  real="$(readlink -f "$script" 2>/dev/null || echo "$script")"
  if [ ! -x "$real" ]; then
    chmod +x "$real"
    log_fix "Made executable: $(basename "$script")"
  fi
done

# ---------------------------------------------------------------------------
# 3. Required directories
# ---------------------------------------------------------------------------

for dir in "${HOME}/prototypes/logs" "${HOME}/schedules/logs"; do
  if [ ! -d "$dir" ]; then
    mkdir -p "$dir"
    log_fix "Created directory: $dir"
  fi
done

# ---------------------------------------------------------------------------
# 4. Registry files exist
# ---------------------------------------------------------------------------

for registry in "${HOME}/prototypes/registry.json" "${HOME}/schedules/registry.json"; do
  if [ ! -f "$registry" ]; then
    mkdir -p "$(dirname "$registry")"
    echo '{}' > "$registry"
    log_fix "Created registry: $registry"
  fi
done

# ---------------------------------------------------------------------------
# 5. Register daily cleanup cron job
# ---------------------------------------------------------------------------

CLEANUP_SCRIPT="${SCRIPTS_DIR}/cleanup.sh"
CLEANUP_TAG="# keypal:cleanup"
if [ -f "$CLEANUP_SCRIPT" ]; then
  CRONTAB_CONTENT="$(crontab -l 2>/dev/null || true)"
  if ! echo "$CRONTAB_CONTENT" | grep -q "$CLEANUP_TAG"; then
    (echo "$CRONTAB_CONTENT"; echo "0 3 * * * ${CLEANUP_SCRIPT} ${CLEANUP_TAG}") | crontab -
    log_fix "Registered daily clean-up cron job (3:00 AM)"
  fi
fi

# ---------------------------------------------------------------------------
# 6. Check SSL certificate expiry
# ---------------------------------------------------------------------------

CHECK_CERT="${SCRIPTS_DIR}/check-cert.sh"
if [ -f "$CHECK_CERT" ] && [ -n "${PUBLIC_DOMAIN:-}" ]; then
  CERT_RESULT="$(bash "$CHECK_CERT" "$PUBLIC_DOMAIN" 2>/dev/null || true)"
  CERT_STATUS="$(echo "$CERT_RESULT" | jq -r '.status // "unknown"' 2>/dev/null)"
  if [ "$CERT_STATUS" = "warning" ] || [ "$CERT_STATUS" = "error" ]; then
    CERT_MSG="$(echo "$CERT_RESULT" | jq -r '.message // ""' 2>/dev/null)"
    log_fix "SSL: $CERT_MSG"
  fi
fi

# ---------------------------------------------------------------------------
# 7. Check dependencies
# ---------------------------------------------------------------------------

command -v jq >/dev/null 2>&1 || log_error "jq is not installed"
command -v git >/dev/null 2>&1 || log_error "git is not installed"
command -v omp >/dev/null 2>&1 || log_error "omp is not installed"

# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

if [ ${#FIXES[@]} -gt 0 ]; then
  FIXES_JSON="$(printf '%s\n' "${FIXES[@]}" | jq -R . | jq -s '.')"
else
  FIXES_JSON='[]'
fi

if [ ${#ERRORS[@]} -gt 0 ]; then
  ERRORS_JSON="$(printf '%s\n' "${ERRORS[@]}" | jq -R . | jq -s '.')"
else
  ERRORS_JSON='[]'
fi

jq -n \
  --argjson fixes "$FIXES_JSON" \
  --argjson errors "$ERRORS_JSON" \
  --arg status "$([ ${#ERRORS[@]} -eq 0 ] && echo "ok" || echo "error")" \
  '{status: $status, fixes_applied: $fixes, errors: $errors}'

[ ${#ERRORS[@]} -eq 0 ] && exit 0 || exit 1
