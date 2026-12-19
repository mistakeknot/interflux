#!/usr/bin/env bash
# Write per-agent capability files for interlock registration.
# Reads agentCapabilities from plugin.json, extracts caps for each agent,
# and writes to ~/.config/clavain/capabilities-<agent-name>.json
set -uo pipefail
trap 'exit 0' ERR

PLUGIN_JSON="${CLAUDE_PLUGIN_ROOT:-}/.claude-plugin/plugin.json"
[[ -f "$PLUGIN_JSON" ]] || exit 0

# Fast-path in pure bash: skip mkdir/jq when plugin.json declares no
# agentCapabilities block. Bypass fast-path whenever an ASCII JSON Unicode
# escape (\u00XX, e.g. agent\u0043apabilities) appears so jq decodes it.
_manifest_text="$(<"$PLUGIN_JSON")"
if [[ "$_manifest_text" != *'"agentCapabilities"'* && "$_manifest_text" != *'\u00'* ]]; then
    exit 0
fi

if ! command -v jq &>/dev/null; then
    echo "[interflux] jq not found — skipping capability registration" >&2
    exit 0
fi

CAPS_DIR="${HOME}/.config/clavain"

# Extract agent paths from agentCapabilities keys and write per-agent files
jq -r '.agentCapabilities // {} | to_entries[] | .key' "$PLUGIN_JSON" 2>/dev/null | while IFS= read -r agent_path; do
    # Derive agent name from path: ./agents/review/fd-architecture.md -> fd-architecture
    agent_name=$(basename "$agent_path" .md)
    caps=$(jq -c --arg path "$agent_path" '.agentCapabilities[$path] // []' "$PLUGIN_JSON" 2>/dev/null)
    if [[ -n "$caps" ]] && [[ "$caps" != "null" ]] && [[ "$caps" != "[]" ]]; then
        [[ -d "$CAPS_DIR" ]] || mkdir -p "$CAPS_DIR"
        echo "$caps" > "${CAPS_DIR}/capabilities-${agent_name}.json"
    fi
done
