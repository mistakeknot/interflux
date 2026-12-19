#!/usr/bin/env bash
# lib-verdict.sh — Verdict file utilities for structured agent handoffs.
# Source this library from sprint/quality-gates skills, synthesis agents, or hooks.
#
# Folded into interflux at lib/lib-verdict.sh (Pollard Wave 3b, from mistakeknot/intersynth).
# Preserves the caller-owned VERDICT_DIR/${agent}.json schema and all 9 public functions.

VERDICT_DIR="${CLAVAIN_VERDICT_DIR:-${VERDICT_DIR:-.clavain/verdicts}}"

[[ -n "${_LIB_VERDICT_LOADED:-}" ]] && declare -F verdict_write >/dev/null 2>&1 && return 0
_LIB_VERDICT_LOADED=1

# Reject empty, hidden (leading dot), path-separating, or control-character agent names.
_verdict_validate_agent() {
    local agent="${1:-}"
    if [[ -z "$agent" || "$agent" == .* || "$agent" == */* || "$agent" =~ [[:cntrl:]] ]]; then
        return 1
    fi
    return 0
}

# Initialize verdict directory and ensure .clavain/verdicts/ is git-ignored.
verdict_init() {
    mkdir -p "$VERDICT_DIR" 2>/dev/null || true
    local git_root gitignore
    if git_root="$(git rev-parse --show-toplevel 2>/dev/null)" && [[ -n "$git_root" ]]; then
        gitignore="${git_root}/.gitignore"
    else
        gitignore=".gitignore"
    fi
    if [[ -f "$gitignore" ]]; then
        grep -qxF '.clavain/verdicts/' "$gitignore" 2>/dev/null || echo '.clavain/verdicts/' >> "$gitignore"
    fi
}

# Write a verdict JSON file atomically.
# Usage: verdict_write <agent-name> <type> <status> <model> <summary> [detail-path] [files-changed] [findings-count] [tokens-spent]
verdict_write() {
    local agent="${1:-}"
    local type="${2:-}"     # verdict | research | implementation
    local status="${3:-}"   # CLEAN | NEEDS_ATTENTION | COMPLETE | PARTIAL | FAILED | BLOCKED | ERROR
    local model="${4:-}"
    local summary="${5:-}"
    local detail_path="${6:-${VERDICT_DIR}/${agent}.md}"
    local files_changed="${7:-[]}"
    local findings_count="${8:-0}"
    local tokens_spent="${9:-0}"

    if ! _verdict_validate_agent "$agent"; then
        echo "verdict_write: invalid agent name: $agent" >&2
        return 1
    fi
    if [[ -z "$type" || -z "$status" || -z "$model" || -z "$summary" ]]; then
        echo "verdict_write: agent, type, status, model, and summary are required" >&2
        return 1
    fi

    verdict_init

    local tmp mode
    tmp="$(mktemp "${VERDICT_DIR}/.${agent}.json.tmp.XXXXXX")" || return 1
    mode="$(printf '%04o' $(( 0666 & ~$(umask) )))"
    if jq -n \
        --arg type "$type" \
        --arg status "$status" \
        --arg model "$model" \
        --arg summary "$summary" \
        --arg detail_path "$detail_path" \
        --argjson files_changed "$files_changed" \
        --argjson findings_count "$findings_count" \
        --argjson tokens_spent "$tokens_spent" \
        --arg timestamp "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
        '{type: $type, status: $status, model: $model, tokens_spent: $tokens_spent,
          files_changed: $files_changed, findings_count: $findings_count,
          summary: $summary, detail_path: $detail_path, timestamp: $timestamp}' \
        > "$tmp"; then
        chmod "$mode" "$tmp" 2>/dev/null || true
        mv -f "$tmp" "${VERDICT_DIR}/${agent}.json"
    else
        rm -f "$tmp"
        return 1
    fi
}

# Read a single verdict's structured header (one-line summary).
# Usage: verdict_read <agent-name>
# Output: STATUS	MODEL	SUMMARY (tab-separated)
verdict_read() {
    local agent="${1:-}"
    _verdict_validate_agent "$agent" || return 1
    local f="${VERDICT_DIR}/${agent}.json"
    [[ -f "$f" ]] || return 1
    jq -r '"\(.status)\t\(.model)\t\(.summary)"' "$f" 2>/dev/null
}

# Parse all verdicts and output a summary table.
# Output: one line per agent — STATUS	AGENT	SUMMARY (tab-separated)
verdict_parse_all() {
    [[ -d "$VERDICT_DIR" ]] || return 0
    local f agent
    for f in "$VERDICT_DIR"/*.json; do
        [[ -f "$f" ]] || continue
        agent="$(basename "$f" .json)"
        jq -r --arg a "$agent" '"\(.status)\t\($a)\t\(.summary)"' "$f" 2>/dev/null || true
    done
    return 0
}

# Count verdicts by status.
# Output: "3 CLEAN, 1 NEEDS_ATTENTION" (or "0 verdicts")
verdict_count_by_status() {
    [[ -d "$VERDICT_DIR" ]] || { echo "0 verdicts"; return 0; }
    local counts="" status count f s
    for status in CLEAN NEEDS_ATTENTION BLOCKED ERROR COMPLETE PARTIAL FAILED; do
        count=0
        for f in "$VERDICT_DIR"/*.json; do
            [[ -f "$f" ]] || continue
            s="$(jq -r '.status // ""' "$f" 2>/dev/null)" || s=""
            [[ "$s" == "$status" ]] && count=$((count + 1))
        done
        [[ $count -gt 0 ]] && counts="${counts}${count} ${status}, "
    done
    counts="${counts%, }"
    echo "${counts:-0 verdicts}"
}

# Get only NEEDS_ATTENTION or FAILED verdicts with detail paths.
# Output: AGENT	FINDINGS_COUNT	DETAIL_PATH (tab-separated)
verdict_get_attention() {
    [[ -d "$VERDICT_DIR" ]] || return 0
    local f s agent
    for f in "$VERDICT_DIR"/*.json; do
        [[ -f "$f" ]] || continue
        s="$(jq -r '.status // ""' "$f" 2>/dev/null)" || s=""
        if [[ "$s" == "NEEDS_ATTENTION" || "$s" == "FAILED" ]]; then
            agent="$(basename "$f" .json)"
            jq -r --arg a "$agent" '"\($a)\t\(.findings_count)\t\(.detail_path)"' "$f" 2>/dev/null || true
        fi
    done
    return 0
}

# Remove all verdict files (called at sprint start).
verdict_clean() {
    [[ -d "$VERDICT_DIR" ]] || return 0
    rm -f "$VERDICT_DIR"/*.json "$VERDICT_DIR"/.*.json.tmp* 2>/dev/null || true
    return 0
}

# Total tokens spent across all verdicts.
verdict_total_tokens() {
    [[ -d "$VERDICT_DIR" ]] || { echo "0"; return 0; }
    local total=0 f t
    for f in "$VERDICT_DIR"/*.json; do
        [[ -f "$f" ]] || continue
        t="$(jq -r '.tokens_spent // 0' "$f" 2>/dev/null)" || t=0
        [[ "$t" =~ ^[0-9]+$ ]] || t=0
        total=$((total + 10#$t))
    done
    echo "$total"
}

# Auto-create beads for critical verdict findings (opt-in via INTERSYNTH_AUTO_BEAD=true).
verdict_auto_create_beads() {
    [[ "${INTERSYNTH_AUTO_BEAD:-}" == "true" ]] || return 0
    command -v bd >/dev/null 2>&1 || return 0

    local verdicts_dir="${1:-${VERDICT_DIR}}"
    [[ -d "$verdicts_dir" ]] || return 0

    # Session-scoped dedup map: agent-name -> bead-id
    # Uses agent name (filename without .json) as stable key, not summary text.
    local session_id="${CLAUDE_SESSION_ID:-$$}"
    local bead_map="/tmp/intersynth-bead-map-${session_id}.json"
    [[ -f "$bead_map" ]] || echo '{}' > "$bead_map"

    local created=0 verdict_file
    for verdict_file in "$verdicts_dir"/*.json; do
        [[ -f "$verdict_file" ]] || continue

        local status agent summary agent_key
        status="$(jq -r '.status // ""' "$verdict_file" 2>/dev/null)" || status=""
        [[ "$status" == "NEEDS_ATTENTION" ]] || continue

        # Dedup key: agent name from filename (stable identifier)
        agent_key="$(basename "$verdict_file" .json)"
        agent="$(jq -r --arg fallback "$agent_key" '.agent // $fallback' "$verdict_file" 2>/dev/null)" || agent="$agent_key"
        summary="$(jq -r '.summary // ""' "$verdict_file" 2>/dev/null)" || summary=""
        [[ -n "$summary" ]] || continue

        # Check session map first (O(1), no bd call)
        local mapped_id
        mapped_id="$(jq -r --arg k "$agent_key" '.[$k] // empty' "$bead_map" 2>/dev/null)" || mapped_id=""
        [[ -z "$mapped_id" ]] || continue

        # Fallback: check open beads with longer prefix (50 chars) and status filter
        local title="Review finding: ${summary:0:60}"
        local existing
        existing="$(bd list --status=open --json --quiet 2>/dev/null \
            | jq -r --arg prefix "${summary:0:50}" \
                'if type == "array" then [.[] | select(.title | tostring | contains($prefix))] | length else 0 end' \
            2>/dev/null || echo "0")"
        [[ "$existing" =~ ^[0-9]+$ ]] || existing=0
        [[ "$existing" -eq 0 ]] || continue

        # Create bead
        local new_id
        new_id="$(bd create --title="$title" --type=task --priority=1 --description="From $agent review. $summary" 2>&1 | grep -oE 'iv-[a-z0-9]+' || echo "")"
        if [[ -n "$new_id" ]]; then
            # Record in session map to prevent duplicates on re-invocation
            local tmp_map
            tmp_map="$(mktemp "${bead_map}.XXXXXX")" || continue
            if jq --arg k "$agent_key" --arg v "$new_id" '. + {($k): $v}' "$bead_map" > "$tmp_map" 2>/dev/null; then
                mv -f "$tmp_map" "$bead_map"
                created=$((created + 1))
            else
                rm -f "$tmp_map"
            fi
        fi
    done

    if [[ "$created" -gt 0 ]]; then
        echo "[intersynth] Auto-created $created beads from critical verdict findings" >&2
    fi
    return 0
}
