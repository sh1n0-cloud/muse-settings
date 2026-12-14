#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
gate=(python3 "$SCRIPT_DIR/unified-gate.py" --hook "${HATCH_HOOK_ID:?HATCH_HOOK_ID is unset}")
if [[ "${HATCH_HOOK_DRY_RUN:-0}" == "1" ]]; then
  source "$HATCH_HOOK_RUNTIME"
  result="$("${gate[@]}")" || result="SILENT"
  log "unified gate dry run" "$(printf '%s\n' "$result" | head -n 1)"
elif "${gate[@]}" --dispatch; then
  # wake自身がランタイムに応答済みなので、silentを重ねない。
  exit 0
else
  source "$HATCH_HOOK_RUNTIME"
fi
silent "unified gate silent"
