#!/usr/bin/env bash
# fluxbench-qualify.sh — run qualification suite for a candidate model
# Usage: fluxbench-qualify.sh <model-slug> [--mock] [--emit] [--score] [--fixtures-dir <dir>] [--work-dir <dir>]
#
# Modes:
#   --mock                 Single-pass mock qualification (ground-truth as model output)
#   --emit                 Emit JSON descriptors for orchestrator (real mode), then exit
#   --score --work-dir D   Score completed responses from work directory (real mode)
#   (none of the above)    Error — must specify --mock, --emit, or --score
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_DIR="${SCRIPT_DIR}/../config/flux-drive"
DEFAULT_FIXTURES_DIR="${SCRIPT_DIR}/../tests/fixtures/qualification"
MODEL_REGISTRY="${MODEL_REGISTRY:-${CONFIG_DIR}/model-registry.yaml}"

# shellcheck source=lib-registry.sh
source "${SCRIPT_DIR}/lib-registry.sh"

# --- Argument parsing ---
model_slug=""
mock_mode=false
emit_mode=false
score_mode=false
fixtures_dir="$DEFAULT_FIXTURES_DIR"
work_dir=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --mock)         mock_mode=true; shift ;;
    --emit)         emit_mode=true; shift ;;
    --score)        score_mode=true; shift ;;
    --fixtures-dir) fixtures_dir="$2"; shift 2 ;;
    --work-dir)     work_dir="$2"; shift 2 ;;
    -*)             echo "Error: unknown flag $1" >&2; exit 1 ;;
    *)
      if [[ -z "$model_slug" ]]; then
        model_slug="$1"; shift
      else
        echo "Error: unexpected argument $1" >&2; exit 1
      fi
      ;;
  esac
done

[[ -n "$model_slug" ]] || { echo "Usage: fluxbench-qualify.sh <model-slug> [--mock] [--emit] [--score] [--fixtures-dir <dir>] [--work-dir <dir>]" >&2; exit 1; }

# Validate model_slug format (matches discover-merge.sh VALID_SLUG pattern)
if [[ ! "$model_slug" =~ ^[a-zA-Z0-9][a-zA-Z0-9/_.-]{0,127}$ ]]; then
  echo "Error: invalid model slug format: $model_slug" >&2
  echo "  Slug must match: ^[a-zA-Z0-9][a-zA-Z0-9/_.-]{0,127}$" >&2
  exit 1
fi

# --- Validate mode flags (exactly one required) ---
mode_count=0
$mock_mode && mode_count=$((mode_count + 1))
$emit_mode && mode_count=$((mode_count + 1))
$score_mode && mode_count=$((mode_count + 1))
if [[ $mode_count -eq 0 ]]; then
  echo "Error: must specify one of --mock, --emit, or --score" >&2; exit 1
fi
if [[ $mode_count -gt 1 ]]; then
  echo "Error: --mock, --emit, and --score are mutually exclusive" >&2; exit 1
fi

# --- Shared: compute aggregate format_compliance_rate ---
_compute_format_compliance_rate() {
  local valid="$1" total="$2"
  if [[ $total -gt 0 ]]; then
    export _FB_VALID="$valid"
    export _FB_TOTAL="$total"
    python3 -c "
import os
print(round(int(os.environ['_FB_VALID']) / int(os.environ['_FB_TOTAL']), 4))
"
  else
    echo "0.0"
  fi
}

# --- Shared: compute avg_metrics across scored fixtures ---
_compute_avg_metrics() {
  local fc_rate="$1"
  shift
  local -a result_files=("$@")
  if [[ ${#result_files[@]} -gt 0 ]]; then
    export _FB_FC_RATE="$fc_rate"
    python3 -c "
import json, sys, os

fc_rate = float(os.environ['_FB_FC_RATE'])
results = []
for path in sys.argv[1:]:
    with open(path) as f:
        results.append(json.load(f))

metrics = {}
for key in ['fluxbench-finding-recall', 'fluxbench-false-positive-rate',
            'fluxbench-severity-accuracy']:
    vals = [r['metrics'][key] for r in results if r['metrics'].get(key) is not None]
    if vals:
        metrics[key] = round(sum(vals) / len(vals), 4)

metrics['fluxbench-format-compliance'] = fc_rate

print(json.dumps(metrics))
" "${result_files[@]}"
  else
    echo "{}"
  fi
}

# --- Shared: write summary JSONL entry with correct aggregate metrics ---
_write_summary_jsonl() {
  local model_slug="$1" qual_run_id="$2" timestamp="$3"
  local format_compliance_rate="$4" avg_metrics="$5" tmp_dir="$6"

  local summary_result="${tmp_dir}/summary-result.json"

  jq -n \
    --arg model_slug "$model_slug" \
    --arg qual_run_id "summary-${qual_run_id}" \
    --arg timestamp "$timestamp" \
    --argjson format_compliance_rate "$format_compliance_rate" \
    --argjson avg_metrics "$avg_metrics" \
    '{
      model_slug: $model_slug,
      qualification_run_id: $qual_run_id,
      timestamp: $timestamp,
      format_compliance_rate: $format_compliance_rate,
      metrics: $avg_metrics,
      is_summary: true,
      fixture_count: ($avg_metrics | length)
    }' > "$summary_result"

  local json_line
  json_line=$(jq -c . "$summary_result")
  local results_jsonl="${FLUXBENCH_RESULTS_JSONL:-${SCRIPT_DIR}/../data/fluxbench-results.jsonl}"
  mkdir -p "$(dirname "$results_jsonl")"
  (flock -x 200; echo "$json_line" >> "$results_jsonl") 200>"${results_jsonl}.lock"
}

# --- Shared: atomic registry update ---
_update_registry() {
  # Build the merge payload (status + qualified_via + optional fluxbench metrics)
  # via a single python invocation, then apply it through registry_atomic_mutate.
  # The mutate helper acquires its own flock, so this function MUST NOT be
  # called from inside an existing flock on ${MODEL_REGISTRY}.lock.
  local slug="$_FB_SLUG"
  local new_status="$_FB_STATUS"
  local qual_mode="${_FB_QUAL_MODE:-}"
  local avg_json="${_FB_AVG_METRICS:-{\}}"

  if [[ "$qual_mode" != "real" && "$qual_mode" != "mock" ]]; then
    echo "Error: _FB_QUAL_MODE must be real or mock, got: ${qual_mode!r}" >&2
    return 1
  fi

  # Compute the fields-merge payload + the if-absent baseline payload.
  # Output is line-delimited (3 lines) so JSON whitespace doesn't break IFS splitting.
  local payload_json baseline_json should_baseline
  {
    read -r payload_json
    read -r baseline_json
    read -r should_baseline
  } < <(
    _FB_STATUS="$new_status" \
    _FB_QUAL_MODE="$qual_mode" \
    _FB_AVG_METRICS="$avg_json" \
    python3 -c "
import json, os
status = os.environ['_FB_STATUS']
qual_mode = os.environ['_FB_QUAL_MODE']
metrics = json.loads(os.environ.get('_FB_AVG_METRICS') or '{}')

merge = {'status': status, 'qualified_via': qual_mode}
if metrics:
    merge['fluxbench'] = {
        'format_compliance':  metrics.get('fluxbench-format-compliance'),
        'finding_recall':     metrics.get('fluxbench-finding-recall'),
        'false_positive_rate': metrics.get('fluxbench-false-positive-rate'),
        'severity_accuracy':  metrics.get('fluxbench-severity-accuracy'),
    }

baseline = ''
should = '0'
if status in ('auto-qualified', 'qualified') and metrics:
    baseline_obj = {
        'fluxbench-format-compliance':  metrics.get('fluxbench-format-compliance'),
        'fluxbench-finding-recall':     metrics.get('fluxbench-finding-recall'),
        'fluxbench-false-positive-rate': metrics.get('fluxbench-false-positive-rate'),
        'fluxbench-severity-accuracy':  metrics.get('fluxbench-severity-accuracy'),
    }
    baseline = json.dumps(baseline_obj)
    should = '1'

print(json.dumps(merge))
print(baseline if baseline else 'NONE')
print(should)
"
  )

  local rc=0
  registry_atomic_mutate "$MODEL_REGISTRY" merge-fields "$slug" "$payload_json" || rc=$?
  if [[ $rc -ne 0 ]]; then
    echo "Error: registry merge-fields failed (rc=$rc)" >&2
    return 1
  fi

  if [[ "$should_baseline" == "1" && "$baseline_json" != "NONE" ]]; then
    rc=0
    registry_atomic_mutate "$MODEL_REGISTRY" set-field-if-absent "$slug" "qualified_baseline" "$baseline_json" || rc=$?
    if [[ $rc -ne 0 ]]; then
      echo "Error: registry set-field-if-absent for qualified_baseline failed (rc=$rc)" >&2
      return 1
    fi
    # If the baseline was already set, lib_registry preserves it silently. Print a
    # post-write check so the legacy "preserving existing baseline" message still
    # appears when relevant.
    local current
    current=$(python3 -c "
import yaml, json, sys, os
reg = yaml.safe_load(open('$MODEL_REGISTRY')) or {}
m = (reg.get('models') or {}).get('$slug') or {}
b = m.get('qualified_baseline') or {}
new = json.loads('''$baseline_json''')
print('preserved' if b != new else 'set')
" 2>/dev/null)
    if [[ "$current" == "preserved" ]]; then
      echo "  qualified_baseline already set — preserving existing baseline" >&2
    fi
  fi
}

# --- Validate fixtures directory (needed for --mock and --emit) ---
if $mock_mode || $emit_mode; then
  [[ -d "$fixtures_dir" ]] || { echo "Error: fixtures directory not found: $fixtures_dir" >&2; exit 1; }

  fixture_dirs=()
  for d in "$fixtures_dir"/fixture-*/; do
    [[ -d "$d" ]] && fixture_dirs+=("$d")
  done

  [[ ${#fixture_dirs[@]} -gt 0 ]] || { echo "Error: no fixture-* directories found in $fixtures_dir" >&2; exit 1; }
fi

# --- Validate --score prerequisites ---
if $score_mode; then
  [[ -n "$work_dir" ]] || { echo "Error: --score requires --work-dir <path>" >&2; exit 1; }
  [[ -d "$work_dir" ]] || { echo "Error: work directory not found: $work_dir" >&2; exit 1; }
  [[ -f "${work_dir}/manifest.json" ]] || { echo "Error: manifest.json not found in work directory: $work_dir" >&2; exit 1; }
fi

# ============================================================
# --emit mode: output JSON descriptors for orchestrator, exit
# ============================================================
if $emit_mode; then
  work_dir=$(mktemp -d /tmp/fluxbench-qual-XXXX)
  manifest_entries=()
  manifest_detail=()

  for fixture_dir in "${fixture_dirs[@]}"; do
    fixture_id=$(basename "$fixture_dir")
    ground_truth="${fixture_dir}/ground-truth.json"

    [[ -f "$ground_truth" ]] || { echo "Warning: no ground-truth.json in $fixture_dir — skipping" >&2; continue; }

    # Extract agent_type from ground-truth
    agent_type=$(jq -r '.agent_type // "unknown"' "$ground_truth")

    # Create response directory
    mkdir -p "${work_dir}/${fixture_id}"

    abs_fixture_dir="$(cd "$fixture_dir" && pwd)"
    response_path="${work_dir}/${fixture_id}/response.json"
    ground_truth_abs="${abs_fixture_dir}/ground-truth.json"
    document_path="${abs_fixture_dir}/document.md"

    # Output JSON descriptor to stdout (one per line)
    export _FB_EMIT_FIXTURE_ID="$fixture_id"
    export _FB_EMIT_SLUG="$model_slug"
    export _FB_EMIT_DOC_PATH="$document_path"
    export _FB_EMIT_AGENT_TYPE="$agent_type"
    export _FB_EMIT_RESP_PATH="$response_path"
    export _FB_EMIT_GT_PATH="$ground_truth_abs"
    python3 -c "
import json, os
desc = {
    'action': 'qualify',
    'fixture_id': os.environ['_FB_EMIT_FIXTURE_ID'],
    'model_slug': os.environ['_FB_EMIT_SLUG'],
    'document_path': os.environ['_FB_EMIT_DOC_PATH'],
    'agent_type': os.environ['_FB_EMIT_AGENT_TYPE'],
    'response_path': os.environ['_FB_EMIT_RESP_PATH'],
    'ground_truth_path': os.environ['_FB_EMIT_GT_PATH'],
}
print(json.dumps(desc))
"

    manifest_entries+=("$fixture_id")
    export _FB_DETAIL_FID="$fixture_id"
    export _FB_DETAIL_GT="$ground_truth_abs"
    manifest_detail+=("$(python3 -c "
import json, os
print(json.dumps({'fixture_id': os.environ['_FB_DETAIL_FID'], 'ground_truth_path': os.environ['_FB_DETAIL_GT']}, separators=(',', ':')))
")")
  done

  # Write manifest (includes fixtures_detail with ground_truth_path per fixture)
  export _FB_EMIT_WORK_DIR="$work_dir"
  export _FB_EMIT_MANIFEST_SLUG="$model_slug"
  export _FB_EMIT_MANIFEST_ENTRIES="$(printf '%s\n' "${manifest_entries[@]}")"
  export _FB_EMIT_MANIFEST_DETAIL="$(printf '%s\n' "${manifest_detail[@]}")"
  python3 -c "
import json, os

work_dir = os.environ['_FB_EMIT_WORK_DIR']
slug = os.environ['_FB_EMIT_MANIFEST_SLUG']
entries_raw = os.environ['_FB_EMIT_MANIFEST_ENTRIES']
entries = [e for e in entries_raw.strip().split('\n') if e]

detail_raw = os.environ.get('_FB_EMIT_MANIFEST_DETAIL', '')
detail = []
for line in detail_raw.strip().split('\n'):
    if line.strip():
        detail.append(json.loads(line))

manifest = {
    'model_slug': slug,
    'work_dir': work_dir,
    'fixtures': entries,
    'fixtures_detail': detail,
}
with open(os.path.join(work_dir, 'manifest.json'), 'w') as f:
    json.dump(manifest, f, indent=2)
"

  echo "work_dir=${work_dir}" >&2
  echo "Next: dispatch model responses, then run:" >&2
  echo "  fluxbench-qualify.sh ${model_slug} --score --work-dir ${work_dir}" >&2
  exit 0
fi

# ============================================================
# --score mode: read completed responses, score, aggregate
# ============================================================
if $score_mode; then
  timestamp=$(date -u +"%Y-%m-%dT%H:%M:%SZ")
  epoch=$(date +%s)
  qual_run_id="qr-${model_slug}-${epoch}"

  echo "Starting score phase: $qual_run_id" >&2
  echo "  Model: $model_slug" >&2
  echo "  Work dir: $work_dir" >&2

  # Read manifest
  export _FB_SCORE_MANIFEST="${work_dir}/manifest.json"
  fixture_list=$(python3 -c "
import json, os
with open(os.environ['_FB_SCORE_MANIFEST']) as f:
    m = json.load(f)
for fid in m['fixtures']:
    print(fid)
")

  total_fixtures=0
  valid_outputs=0
  all_results=()
  overall_pass=true
  failure_reasons=()

  # Create a temp dir for scoring artifacts (cleaned up on exit)
  score_tmp=$(mktemp -d)
  trap 'rm -rf "$score_tmp"' EXIT

  while IFS= read -r fixture_id; do
    [[ -n "$fixture_id" ]] || continue
    total_fixtures=$((total_fixtures + 1))

    response_file="${work_dir}/${fixture_id}/response.json"
    # Read ground_truth_path from manifest detail if available (written by --emit)
    export _FB_CUR_FIXTURE="$fixture_id"
    manifest_gt=$(python3 -c "
import json, os
with open(os.environ['_FB_SCORE_MANIFEST']) as f:
    m = json.load(f)
for fid in m.get('fixtures_detail', []):
    if fid.get('fixture_id') == os.environ.get('_FB_CUR_FIXTURE', ''):
        print(fid.get('ground_truth_path', ''))
        break
" 2>/dev/null) || manifest_gt=""
    # Fall back to fixtures_dir derivation if manifest detail unavailable
    # Validate manifest path stays within fixtures dir (prevent path redirect via tampered manifest)
    if [[ -n "$manifest_gt" && -f "$manifest_gt" ]]; then
      # python3, not `realpath -m`: macOS realpath has no -m
      _real_gt=$(python3 -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$manifest_gt")
      _real_fixtures=$(python3 -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$fixtures_dir")
      if [[ "$_real_gt" == "$_real_fixtures"/* ]]; then
        ground_truth="$manifest_gt"
      else
        echo "  Warning: manifest ground_truth_path outside fixtures dir, using default" >&2
        ground_truth="${fixtures_dir}/${fixture_id}/ground-truth.json"
      fi
    else
      ground_truth="${fixtures_dir}/${fixture_id}/ground-truth.json"
    fi

    echo "  Scoring fixture: $fixture_id" >&2

    # Check ground-truth exists first (before counting valid_outputs)
    if [[ ! -f "$ground_truth" ]]; then
      echo "  FAIL: $fixture_id — ground-truth not found: $ground_truth" >&2
      overall_pass=false
      failure_reasons+=("$fixture_id: ground-truth missing")
      continue
    fi

    # Check response file exists
    if [[ ! -f "$response_file" ]]; then
      echo "  FAIL: $fixture_id — response file missing: $response_file" >&2
      overall_pass=false
      failure_reasons+=("$fixture_id: response file missing")
      continue
    fi

    # Validate response is valid JSON with findings array
    if ! jq -e '.findings' "$response_file" >/dev/null 2>&1; then
      echo "  FAIL: $fixture_id — response missing findings array" >&2
      overall_pass=false
      failure_reasons+=("$fixture_id: response missing findings array")
      continue
    fi

    valid_outputs=$((valid_outputs + 1))

    agent_type=$(jq -r '.agent_type // "unknown"' "$ground_truth")

    qual_output="${score_tmp}/${fixture_id}-qual-output.json"
    result_output="${score_tmp}/${fixture_id}-result.json"

    # Build qualification output JSON from response
    jq -n \
      --arg model_slug "$model_slug" \
      --arg qual_run_id "$qual_run_id" \
      --arg agent_type "$agent_type" \
      --arg timestamp "$timestamp" \
      --argjson findings "$(jq -c '.findings // []' "$response_file")" \
      --argjson format_compliance_rate 1.0 \
      '{
        model_slug: $model_slug,
        findings: $findings,
        format_compliance_rate: $format_compliance_rate,
        metadata: {
          qualification_run_id: $qual_run_id,
          agent_type: $agent_type,
          baseline_model: "ground-truth",
          timestamp: $timestamp
        }
      }' > "$qual_output"

    # Invoke fluxbench-score.sh
    if ! bash "${SCRIPT_DIR}/fluxbench-score.sh" "$qual_output" "$ground_truth" "$result_output" 2>&1; then
      echo "  Error: scoring failed for $fixture_id" >&2
      overall_pass=false
      failure_reasons+=("$fixture_id: scoring failed")
      continue
    fi

    # Check gate results
    fixture_pass=$(jq -r '.overall_pass' "$result_output")
    if [[ "$fixture_pass" != "true" ]]; then
      overall_pass=false
      failed_gates=$(jq -r '
        .gate_results | to_entries[]
        | select(.value.passed == false)
        | "\(.key)=\(.value.value) (threshold: \(.value.threshold))"
      ' "$result_output" | tr '\n' '; ')
      failure_reasons+=("$fixture_id: $failed_gates")
      echo "  FAIL: $fixture_id — $failed_gates" >&2
    else
      echo "  PASS: $fixture_id" >&2
    fi

    all_results+=("$result_output")
  done <<< "$fixture_list"

  echo "  Mode: real" >&2

  # --- Compute final format_compliance_rate ---
  format_compliance_rate=$(_compute_format_compliance_rate "$valid_outputs" "$total_fixtures")

  echo "" >&2
  echo "Qualification summary:" >&2
  echo "  Format compliance rate: $format_compliance_rate" >&2
  echo "  Fixtures passed: $((total_fixtures - ${#failure_reasons[@]}))/$total_fixtures" >&2

  # --- Aggregate scores across all fixtures ---
  avg_metrics=$(_compute_avg_metrics "$format_compliance_rate" "${all_results[@]}")

  # --- Write summary JSONL with correct aggregate metrics (P0-5 fix) ---
  _write_summary_jsonl "$model_slug" "$qual_run_id" "$timestamp" "$format_compliance_rate" "$avg_metrics" "$score_tmp"

  # --- Decide status ---
  if [[ "$overall_pass" == "true" ]]; then
    new_status="auto-qualified"
    echo "  Result: QUALIFIED — promoting to $new_status" >&2
  else
    new_status="candidate"
    echo "  Result: NOT QUALIFIED — remaining as $new_status" >&2
    for reason in "${failure_reasons[@]}"; do
      echo "    - $reason" >&2
    done
  fi

  # --- Update model-registry.yaml ---
  export _FB_QUAL_MODE="real"

  if [[ -f "$MODEL_REGISTRY" ]]; then
    # _update_registry uses lib-registry.sh's registry_atomic_mutate which
    # acquires its own flock with a 30s timeout per atomic mutation. No outer
    # flock here — that would self-deadlock the inner one (flock(2) is per-FD).
    export _FB_SLUG="$model_slug"
    export _FB_STATUS="$new_status"
    export _FB_AVG_METRICS="${avg_metrics:-"{}"}"
    if ! _update_registry; then
      echo "  Error: registry write failed" >&2
      exit 1
    fi
    echo "  Registry updated: $MODEL_REGISTRY" >&2
  else
    echo "  Warning: could not update registry (registry file missing)" >&2
  fi

  echo "" >&2
  echo "Qualification run $qual_run_id complete." >&2
  exit 0
fi

# ============================================================
# --mock mode: single-pass qualification (existing behavior)
# ============================================================

# --- Qualification run metadata ---
timestamp=$(date -u +"%Y-%m-%dT%H:%M:%SZ")
epoch=$(date +%s)
qual_run_id="qr-${model_slug}-${epoch}"

echo "Starting qualification run: $qual_run_id" >&2
echo "  Model: $model_slug" >&2
echo "  Fixtures: ${#fixture_dirs[@]}" >&2
echo "  Mode: mock" >&2

# --- Temp workspace ---
mock_work_dir=$(mktemp -d)
trap 'rm -rf "$mock_work_dir"' EXIT

# --- Run each fixture ---
total_fixtures=${#fixture_dirs[@]}
valid_outputs=0
all_results=()
overall_pass=true
failure_reasons=()

for fixture_dir in "${fixture_dirs[@]}"; do
  fixture_id=$(basename "$fixture_dir")
  ground_truth="${fixture_dir}/ground-truth.json"

  [[ -f "$ground_truth" ]] || { echo "Warning: no ground-truth.json in $fixture_dir — skipping" >&2; continue; }

  echo "  Scoring fixture: $fixture_id" >&2

  # Extract agent_type from ground-truth
  agent_type=$(jq -r '.agent_type // "unknown"' "$ground_truth")

  # In mock mode, use ground-truth as the model output (perfect run)
  model_output="$ground_truth"
  valid_outputs=$((valid_outputs + 1))

  # Build qualification-output.json per fixture
  qual_output="${mock_work_dir}/${fixture_id}-qual-output.json"
  result_output="${mock_work_dir}/${fixture_id}-result.json"

  # Build qualification output JSON
  jq -n \
    --arg model_slug "$model_slug" \
    --arg qual_run_id "$qual_run_id" \
    --arg agent_type "$agent_type" \
    --arg timestamp "$timestamp" \
    --argjson findings "$(jq -c '.findings // []' "$model_output")" \
    --argjson format_compliance_rate 1.0 \
    '{
      model_slug: $model_slug,
      findings: $findings,
      format_compliance_rate: $format_compliance_rate,
      metadata: {
        qualification_run_id: $qual_run_id,
        agent_type: $agent_type,
        baseline_model: "ground-truth",
        timestamp: $timestamp
      }
    }' > "$qual_output"

  # Invoke fluxbench-score.sh — ground-truth is the baseline
  if ! bash "${SCRIPT_DIR}/fluxbench-score.sh" "$qual_output" "$ground_truth" "$result_output" 2>&1; then
    echo "  Error: scoring failed for $fixture_id" >&2
    overall_pass=false
    failure_reasons+=("$fixture_id: scoring failed")
    continue
  fi

  # Check gate results
  fixture_pass=$(jq -r '.overall_pass' "$result_output")
  if [[ "$fixture_pass" != "true" ]]; then
    overall_pass=false
    # Collect which gates failed
    failed_gates=$(jq -r '
      .gate_results | to_entries[]
      | select(.value.passed == false)
      | "\(.key)=\(.value.value) (threshold: \(.value.threshold))"
    ' "$result_output" | tr '\n' '; ')
    failure_reasons+=("$fixture_id: $failed_gates")
    echo "  FAIL: $fixture_id — $failed_gates" >&2
  else
    echo "  PASS: $fixture_id" >&2
  fi

  all_results+=("$result_output")
done

# --- Compute final format_compliance_rate ---
format_compliance_rate=$(_compute_format_compliance_rate "$valid_outputs" "$total_fixtures")

echo "" >&2
echo "Qualification summary:" >&2
echo "  Format compliance rate: $format_compliance_rate" >&2
echo "  Fixtures passed: $((total_fixtures - ${#failure_reasons[@]}))/$total_fixtures" >&2

# --- Aggregate scores across all fixtures ---
avg_metrics=$(_compute_avg_metrics "$format_compliance_rate" "${all_results[@]}")

# --- Write summary JSONL with correct aggregate metrics (P0-5 fix) ---
_write_summary_jsonl "$model_slug" "$qual_run_id" "$timestamp" "$format_compliance_rate" "$avg_metrics" "$mock_work_dir"

# --- Decide status ---
if [[ "$overall_pass" == "true" ]]; then
  new_status="auto-qualified"
  echo "  Result: QUALIFIED — promoting to $new_status" >&2
else
  new_status="candidate"
  echo "  Result: NOT QUALIFIED — remaining as $new_status" >&2
  for reason in "${failure_reasons[@]}"; do
    echo "    - $reason" >&2
  done
fi

# --- Update model-registry.yaml ---
export _FB_QUAL_MODE="mock"

if [[ -f "$MODEL_REGISTRY" ]]; then
  # flock -w 30 prevents silent hangs when a concurrent writer holds the lock.
  _fq_flock_rc=0
  (
    flock -w 30 -x 201 || exit 3
    export _FB_SLUG="$model_slug"
    export _FB_STATUS="$new_status"
    export _FB_AVG_METRICS="${avg_metrics:-"{}"}"
    _update_registry
  ) 201>"${MODEL_REGISTRY}.lock" || _fq_flock_rc=$?
  if [[ $_fq_flock_rc -eq 3 ]]; then
    echo "  Error: registry lock timeout after 30s (mock mode)" >&2
    exit 1
  elif [[ $_fq_flock_rc -ne 0 ]]; then
    echo "  Error: registry write failed in mock mode (rc=$_fq_flock_rc)" >&2
    exit 1
  fi
  echo "  Registry updated: $MODEL_REGISTRY" >&2
else
  echo "  Warning: could not update registry (registry file missing)" >&2
fi

echo "" >&2
echo "Qualification run $qual_run_id complete." >&2
