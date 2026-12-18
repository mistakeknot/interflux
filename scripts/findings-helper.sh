#!/usr/bin/env bash
# findings-helper.sh — read/write helpers for flux-drive intermediate findings
# Usage:
#   findings-helper.sh write <findings_file> <severity> <agent> <category> <summary> [file_refs...]
#   findings-helper.sh read <findings_file> [--severity blocking|notable|all]
#   findings-helper.sh read-indexes <output_dir>
#   findings-helper.sh convergence <output_dir>
set -euo pipefail

cmd="${1:-}"
shift || true

case "$cmd" in
  write)
    findings_file="$1"; shift
    severity="$1"; shift
    agent="$1"; shift
    category="$1"; shift
    summary="$1"; shift
    # Remaining args are file_refs
    refs="[]"
    if [[ $# -gt 0 ]]; then
      refs=$(printf '%s\n' "$@" | jq -R . | jq -s .)
    fi
    timestamp=$(date -u +"%Y-%m-%dT%H:%M:%SZ")
    # Build JSON line in memory, then write under flock to serialize concurrent appends.
    # Note: echo >> is NOT atomic on regular files (PIPE_BUF only applies to pipes).
    line=$(jq -n -c \
      --arg sev "$severity" \
      --arg agt "$agent" \
      --arg cat "$category" \
      --arg sum "$summary" \
      --arg ts "$timestamp" \
      --argjson refs "$refs" \
      '{severity:$sev, agent:$agt, category:$cat, summary:$sum, file_refs:$refs, timestamp:$ts}')
    # flux-melange can invoke this shared helper from its prose probe path.
    # Scrub in memory before the first write to that run's findings tree.
    if [[ "$PWD/$findings_file" == *"/docs/research/flux-melange/"* ]]; then
      line=$(printf '%s' "$line" | python3 "$(dirname "${BASH_SOURCE[0]}")/../hooks/redact-melange-write.py" --filter)
    fi
    # fd 203: peer-findings.jsonl lock domain. fd 200 was previously used here
    # but collides with the results_jsonl.lock domain in fluxbench-{score,qualify}.sh.
    # See scripts/README.md § flock fd allocation.
    (
      flock -x 203
      echo "$line" >> "$findings_file"
    ) 203>"${findings_file}.lock"
    ;;
  read)
    if [[ $# -lt 1 ]]; then
      echo "Usage: findings-helper.sh read <findings_file> [--severity blocking|notable|all]" >&2
      exit 2
    fi
    findings_file="$1"; shift
    if [[ -z "$findings_file" || "$findings_file" == "--severity" || "$findings_file" == --severity=* ]]; then
      echo "Usage: findings-helper.sh read <findings_file> [--severity blocking|notable|all]" >&2
      exit 2
    fi
    filter="all"
    if [[ $# -gt 0 ]]; then
      case "$1" in
        --severity)
          if [[ $# -lt 2 ]]; then
            echo "Error: --severity requires a value (blocking|notable|all)" >&2
            exit 2
          fi
          filter="$2"
          shift 2
          ;;
        --severity=*)
          filter="${1#--severity=}"
          shift
          ;;
        blocking|notable|all)
          filter="$1"
          shift
          ;;
        *)
          echo "Error: invalid filter argument '$1' (expected [--severity] blocking|notable|all)" >&2
          exit 2
          ;;
      esac
    fi
    if [[ $# -gt 0 ]]; then
      echo "Error: unexpected extra arguments to read: $*" >&2
      exit 2
    fi
    case "$filter" in
      blocking|notable|all) ;;
      *)
        echo "Error: invalid severity '$filter' (expected blocking|notable|all)" >&2
        exit 2
        ;;
    esac
    if ! command -v jq >/dev/null 2>&1 || ! jq -n '1' >/dev/null 2>&1; then
      echo "Error: working jq binary is required" >&2
      exit 127
    fi
    if [[ ! -f "$findings_file" ]]; then
      echo "[]"
      exit 0
    fi
    # Safe read: validate each line as a JSON object before aggregation, stripping
    # any leading UTF-8 BOM on any line. Using `if ...; then ...; fi` prevents a
    # trailing malformed line from tripping `set -e`; skipped lines are reported
    # on stderr so corruption is never silent.
    safe_content=""
    skipped_lines=0
    while IFS= read -r line || [[ -n "$line" ]]; do
      line="${line#$'\xef\xbb\xbf'}"
      [[ -z "$line" ]] && continue
      if printf '%s\n' "$line" | jq -s -e 'length == 1 and (.[0] | type == "object")' >/dev/null 2>&1; then
        if [[ -n "$safe_content" ]]; then
          safe_content+=$'\n'"$line"
        else
          safe_content="$line"
        fi
      else
        skipped_lines=$((skipped_lines + 1))
      fi
    done < "$findings_file"
    if [[ "$skipped_lines" -gt 0 ]]; then
      echo "Warning: skipped ${skipped_lines} invalid JSONL line(s) in ${findings_file}" >&2
    fi
    if [[ -z "$safe_content" ]]; then
      echo "[]"
      exit 0
    fi
    case "$filter" in
      blocking) printf '%s\n' "$safe_content" | jq -s '[.[] | select(type == "object" and .severity == "blocking")]' ;;
      notable)  printf '%s\n' "$safe_content" | jq -s '[.[] | select(type == "object" and .severity == "notable")]' ;;
      all)      printf '%s\n' "$safe_content" | jq -s '.' ;;
    esac
    ;;
  read-indexes)
    # Extract Findings Index blocks from all agent .md files in a directory
    # Usage: findings-helper.sh read-indexes <output_dir>
    output_dir="$1"; shift
    if [[ ! -d "$output_dir" ]]; then
      echo "Error: directory '$output_dir' not found" >&2
      exit 1
    fi
    for f in "$output_dir"/*.md; do
      [[ -f "$f" ]] || continue
      base=$(basename "$f" .md)
      # Skip synthesis outputs and reaction files
      case "$base" in
        summary|synthesis|findings) continue ;;
        *.reactions|*.reactions.error) continue ;;
      esac
      # Extract between "## Findings Index" (any heading depth 2-4, case-insensitive) and next heading
      awk '
        /^#{2,4}[[:space:]]+[Ff]indings[[:space:]]+[Ii]ndex/ { found=1; next }
        found && /^#{2,4}[[:space:]]/ { exit }
        found { print }
      ' "$f" | while IFS= read -r line; do
        if [[ -n "$line" ]]; then echo "$base	$line"; fi
      done || true
    done
    ;;
  convergence)
    # Compute overlap ratio for convergence gate
    # Usage: findings-helper.sh convergence <output_dir>
    # Output: overlap_ratio<TAB>total_findings<TAB>overlapping_findings<TAB>agent_count
    output_dir="$1"; shift
    if [[ ! -d "$output_dir" ]]; then
      echo "Error: directory '$output_dir' not found" >&2
      exit 1
    fi

    # Collect all P0/P1 findings with agent attribution via read-indexes
    raw=$("$0" read-indexes "$output_dir")
    if [[ -z "$raw" ]]; then
      printf '0.0\t0\t0\t0\n'
      exit 0
    fi

    # Parse: agent<TAB>- SEVERITY | ID | "Section" | Title
    # Extract severity and normalized title, count agents per finding
    awk -F'\t' '
    {
      agent = $1
      line = $2
      # Extract severity (P0, P1, etc.)
      if (match(line, /[Pp][0-2]/)) {
        sev = toupper(substr(line, RSTART, RLENGTH))
      } else {
        next
      }
      # Only count P0 and P1
      if (sev != "P0" && sev != "P1") next

      # Extract section from "Section" field (between quotes after second |)
      section = ""
      if (match(line, /"[^"]*"/)) {
        section = substr(line, RSTART+1, RLENGTH-2)
        section = tolower(section)
        gsub(/[^a-zA-Z0-9 ]/, "", section)
        gsub(/[[:space:]]+/, " ", section)
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", section)
      }

      # Normalize title: strip severity/ID prefix, lowercase, strip punctuation
      # Preserve hyphens as spaces to avoid colliding unrelated titles (RXN-04)
      title = line
      gsub(/^-[[:space:]]*/, "", title)
      gsub(/[Pp][0-9]+[[:space:]]*\|[[:space:]]*[A-Za-z]+-[0-9]+[[:space:]]*\|[[:space:]]*"[^"]*"[[:space:]]*\|[[:space:]]*/, "", title)
      gsub(/-/, " ", title)
      gsub(/[^a-zA-Z0-9 ]/, "", title)
      title = tolower(title)
      gsub(/[[:space:]]+/, " ", title)
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", title)

      # Key on section+title to avoid false overlaps across different sections
      key = section ":" title
      if (!(key SUBSEP agent in seen)) {
        seen[key SUBSEP agent] = 1
        agent_count[key]++
      }
      if (!(agent in agents)) {
        agents[agent] = 1
        total_agents++
      }
      if (!(key in findings)) {
        findings[key] = 1
        total_findings++
      }
    }
    END {
      overlapping = 0
      for (k in findings) {
        if (agent_count[k] >= 2) overlapping++
      }
      if (total_findings > 0) {
        ratio = overlapping / total_findings
      } else {
        ratio = 0.0
      }
      printf "%.4f\t%d\t%d\t%d\n", ratio, total_findings, overlapping, total_agents
    }
    ' <<< "$raw"
    ;;
  *)
    echo "Usage: findings-helper.sh {write|read|read-indexes|convergence} <findings_file|output_dir> ..." >&2
    exit 1
    ;;
esac
