#!/usr/bin/env bash
set -uo pipefail
trap 'exit 0' ERR
# interflux session-start hook — source interbase, read budget signal, emit status
# Resolve HOOK_DIR without subshell when BASH_SOURCE[0] is already absolute
case "${BASH_SOURCE[0]}" in
  /*) HOOK_DIR="${BASH_SOURCE[0]%/*}" ;;
  */*) HOOK_DIR="$(cd "${BASH_SOURCE[0]%/*}" && pwd)" ;;
  *) HOOK_DIR="$PWD" ;;
esac
HOOK_INPUT=
IFS= read -r -d '' HOOK_INPUT || :   # consume stdin without spawning cat

# Source interbase (live or stub)
source "$HOOK_DIR/interbase-stub.sh"

# Emit ecosystem status (no-op in stub mode)
ib_session_status

# --- First-run diagnostic (runs once after install) ---
_if_init_dir="${HOME}/.config/interflux"
_if_init_flag="${_if_init_dir}/.initialized"
if [[ ! -f "$_if_init_flag" ]]; then
  mkdir -p "$_if_init_dir"
  _if_missing=()
  command -v jq &>/dev/null || _if_missing+=("jq: required by interflux hooks (install via your package manager)")
  command -v qmd &>/dev/null || _if_missing+=("qmd: enables semantic doc search (install with: bun install -g qmd)")
  [[ -n "${EXA_API_KEY:-}" ]] || _if_missing+=("EXA_API_KEY: enables web search in research agents (set in your shell profile)")
  if [[ ${#_if_missing[@]} -gt 0 ]]; then
    echo "[interflux] First-run setup check — optional dependencies:" >&2
    for _if_item in "${_if_missing[@]}"; do
      echo "  - $_if_item" >&2
    done
    echo "[interflux] interflux works without these, but some features will be degraded." >&2
  fi
  touch "$_if_init_flag"
fi

# --- Budget signal reading (lazy: only invoke jq/git when budget files exist) ---
_if_interband_root="${INTERBAND_ROOT:-${HOME}/.interband}"
_if_budget_dir="${_if_interband_root}/interstat/budget"

# Bypass literal-substring fast-path whenever stdin JSON contains a \u escape
# (e.g. session\u005fid) so jq decodes valid JSON Unicode escapes accurately.
if [[ -z "${FLUX_BUDGET_REMAINING:-}" && -d "$_if_budget_dir" && ( "$HOOK_INPUT" == *'"session_id"'* || "$HOOK_INPUT" == *'\u'* ) ]] && command -v jq &>/dev/null; then
  _if_session_id=$(printf '%s' "$HOOK_INPUT" | jq -r '.session_id // empty' 2>/dev/null)
  if [[ -n "$_if_session_id" ]]; then
    _if_budget_file="${_if_budget_dir}/${_if_session_id}.json"
    if [[ -f "$_if_budget_file" ]]; then
      # Resolve interband.sh lazily — only when a session budget file actually exists.
      _if_interband_lib=""
      for _if_lib_candidate in \
          "${INTERBAND_LIB:-}" \
          "${HOOK_DIR}/../../../infra/interband/lib/interband.sh" \
          "${HOOK_DIR}/../../../interband/lib/interband.sh" \
          "${HOME}/.local/share/interband/lib/interband.sh"; do
        [[ -n "$_if_lib_candidate" && -f "$_if_lib_candidate" ]] && _if_interband_lib="$_if_lib_candidate" && break
      done
      if [[ -z "$_if_interband_lib" ]]; then
        _if_repo_root="$(git -C "$HOOK_DIR" rev-parse --show-toplevel 2>/dev/null || true)"
        if [[ -n "$_if_repo_root" && -f "${_if_repo_root}/../interband/lib/interband.sh" ]]; then
          _if_interband_lib="${_if_repo_root}/../interband/lib/interband.sh"
        fi
      fi

      # Use interband_read_payload for envelope validation if available
      _if_pct=""
      if [[ -n "$_if_interband_lib" ]]; then
        source "$_if_interband_lib" || true
        _if_payload=$(interband_read_payload "$_if_budget_file" 2>/dev/null) || _if_payload=""
        if [[ -n "$_if_payload" ]]; then
          _if_pct=$(printf '%s' "$_if_payload" | jq -r '.pct_consumed // empty' 2>/dev/null)
        fi
      else
        # Fallback: raw jq if interband.sh not available
        _if_pct=$(jq -r '.payload.pct_consumed // empty' "$_if_budget_file" 2>/dev/null)
      fi

      if [[ -n "$_if_pct" ]]; then
        # Validate _if_pct strictly: must be a non-negative numeric (integer or decimal <= 100).
        # A malformed payload coercing to 0 produces awk computing full_budget as "remaining"
        # — phantom headroom in flux-drive dispatch. On invalid pct, skip the export entirely.
        if [[ "$_if_pct" =~ ^[0-9]+(\.[0-9]+)?$ ]] && (( $(awk "BEGIN{print ($_if_pct >= 0 && $_if_pct <= 100)}") )); then
          _if_budget="${INTERSTAT_TOKEN_BUDGET:-500000}"
          [[ "$_if_budget" =~ ^[0-9]+$ ]] || _if_budget=500000
          _if_remaining=$(awk "BEGIN{printf \"%d\", $_if_budget * (100 - $_if_pct) / 100}" 2>/dev/null || echo "")
          if [[ -n "$_if_remaining" && "$_if_remaining" -gt 0 && -n "${CLAUDE_ENV_FILE:-}" ]]; then
            echo "export FLUX_BUDGET_REMAINING=${_if_remaining}" >> "$CLAUDE_ENV_FILE"
          fi
        else
          echo "session-start: ignoring malformed context_pct '$_if_pct' (expected 0-100)" >&2
        fi
      fi
    fi
  fi
fi

# --- FluxBench model awareness (fast pure-awk path + PyYAML fallback on complex/ambiguous YAML) ---
_if_registry="${MODEL_REGISTRY:-${HOOK_DIR}/../config/flux-drive/model-registry.yaml}"
if [[ -f "$_if_registry" ]]; then
  _if_awk_rc=0
  _if_awareness=$(awk '
    function bail() {
      bailed = 1
      exit 42
    }
    function is_yaml11_special_key(k,    lk) {
      lk = tolower(k)
      return (lk == "yes" || lk == "no" || lk == "on" || lk == "off" || \
              lk == "true" || lk == "false" || lk == "y" || lk == "n" || \
              lk == "null" || k == "~")
    }
    function flush_model() {
      if (cur == "") return
      if (req == 1) {
        req_n++
        req_list[req_n] = cur
      }
      if (status == "candidate" && has_fb == 0) {
        cand_n++
        cand_list[cand_n] = cur
      }
    }
    function unquote_simple(v) {
      if (substr(v, 1, 1) == "'"'"'" && substr(v, length(v), 1) == "'"'"'" && length(v) >= 2) {
        return substr(v, 2, length(v) - 2)
      }
      return v
    }
    {
      # Strip trailing CR for CRLF safety; reject tabs/control chars
      sub(/\r$/, "")
      if ($0 ~ /\t/) bail()
      # Blank lines and full-line comments are safe
      if ($0 ~ /^[ ]*$/ || $0 ~ /^[ ]*#/) next
      # Any inline comment, double quote, flow syntax, anchor/alias/tag/directive/block scalar,
      # or YAML document marker falls back to PyYAML for 100% parity.
      if ($0 ~ /[#"{}\[\]&*!|>?%@\\]/ || $0 == "---" || $0 == "...") bail()

      # Strict clean block-YAML line grammar (0, 2, 4, or 6 spaces):
      if ($0 ~ /^[A-Za-z_][A-Za-z0-9_-]*:([ ]+([A-Za-z0-9_.-]+|'"'"'[A-Za-z0-9_.-]+'"'"'))?[ ]*$/) {
        # Top-level mapping key
        flush_model()
        cur = ""
        in_fb = 0
        in_req = 0
        in_status = 0
        in_models = 0
        line = $0
        sub(/[ ]+$/, "", line)
        colon = index(line, ":")
        key = substr(line, 1, colon - 1)
        val = substr(line, colon + 1)
        sub(/^[ ]+/, "", val)
        if (is_yaml11_special_key(key)) bail()
        expect_2 = (val == "" ? 1 : 0)
        expect_4 = 0
        expect_6 = 0
        blk6 = ""
        allow_4_seq = 0
        if (key == "models") {
          if (seen_models || val != "") bail()
          seen_models = 1
          in_models = 1
        }
        next
      }

      if ($0 ~ /^  [A-Za-z_][A-Za-z0-9_.-]*:([ ]+([A-Za-z0-9_.-]+|'"'"'[A-Za-z0-9_.-]+'"'"'))?[ ]*$/) {
        if (!expect_2) bail()
        line = $0
        sub(/^  /, "", line)
        sub(/[ ]+$/, "", line)
        colon = index(line, ":")
        key = substr(line, 1, colon - 1)
        val = substr(line, colon + 1)
        sub(/^[ ]+/, "", val)
        if (is_yaml11_special_key(key)) bail()
        expect_4 = (val == "" ? 1 : 0)
        expect_6 = 0
        blk6 = ""
        allow_4_seq = 0
        in_fb = 0
        in_req = 0
        in_status = 0
        if (!in_models) next
        flush_model()
        # Inline value under models:<slug> or duplicate slug -> PyYAML
        if (val != "" || (key in seen_slug)) bail()
        seen_slug[key] = 1
        cur = key
        status = ""
        req = 0
        has_fb = 0
        seen_status = 0
        seen_req = 0
        seen_fb = 0
        next
      }

      if ($0 ~ /^    - ([A-Za-z0-9_.-]+|'"'"'[A-Za-z0-9_.-]+'"'"')[ ]*$/) {
        if (!expect_4 || !allow_4_seq) bail()
        if (in_models && cur == "") bail()
        if (in_fb || in_req || in_status) bail()
        expect_6 = 0
        blk6 = ""
        next
      }

      if ($0 ~ /^    [A-Za-z_][A-Za-z0-9_.-]*:([ ]+([A-Za-z0-9_.-]+|'"'"'[A-Za-z0-9_.-]+'"'"'))?[ ]*$/) {
        if (!expect_4) bail()
        line = $0
        sub(/^    /, "", line)
        sub(/[ ]+$/, "", line)
        colon = index(line, ":")
        key = substr(line, 1, colon - 1)
        raw_val = substr(line, colon + 1)
        sub(/^[ ]+/, "", raw_val)
        if (is_yaml11_special_key(key)) bail()
        expect_6 = (raw_val == "" ? 1 : 0)
        blk6 = ""
        allow_4_seq = (raw_val == "" ? 1 : 0)
        in_fb = 0
        in_req = 0
        in_status = 0
        if (!in_models) next
        if (cur == "") bail()
        if (key == "status") {
          if (seen_status) bail()
          seen_status = 1
          if (raw_val == "") {
            in_status = 1
            status = ""
          } else {
            status = unquote_simple(raw_val)
          }
        } else if (key == "requalification_needed") {
          if (seen_req) bail()
          seen_req = 1
          # Quoted values, YAML 1.1 ambiguous booleans (on/off/yes/no/y/n/0/1),
          # or any nested mapping/sequence under requalification_needed -> PyYAML
          if (raw_val == "true") {
            req = 1
          } else if (raw_val == "false" || raw_val == "null" || raw_val == "~") {
            req = 0
          } else if (raw_val == "") {
            req = 0
            in_req = 1
          } else {
            bail()
          }
        } else if (key == "fluxbench") {
          if (seen_fb) bail()
          seen_fb = 1
          if (raw_val == "") {
            in_fb = 1
            has_fb = 0
          } else if (raw_val == "null" || raw_val == "~") {
            has_fb = 0
          } else {
            bail()
          }
        }
        next
      }

      if ($0 ~ /^      [A-Za-z_][A-Za-z0-9_.-]*:([ ]+([A-Za-z0-9_.-]+|'"'"'[A-Za-z0-9_.-]+'"'"'))?[ ]*$/) {
        if (!expect_6 || blk6 == "seq") bail()
        if (in_req || in_status) bail()
        line = $0
        sub(/^      /, "", line)
        sub(/[ ]+$/, "", line)
        colon = index(line, ":")
        key = substr(line, 1, colon - 1)
        if (is_yaml11_special_key(key)) bail()
        blk6 = "map"
        allow_4_seq = 0
        if (!in_models) next
        if (cur == "") bail()
        if (in_fb) has_fb = 1
        next
      }

      if ($0 ~ /^      - ([A-Za-z0-9_.-]+|'"'"'[A-Za-z0-9_.-]+'"'"')[ ]*$/) {
        if (!expect_6 || blk6 == "map") bail()
        if (in_fb || in_req || in_status) bail()
        blk6 = "seq"
        allow_4_seq = 0
        next
      }

      # Any unrecognized indentation, unbalanced quote, extra colon, or malformed line -> PyYAML
      bail()
    }
    END {
      if (bailed) exit 42
      flush_model()
      if (req_n > 0) {
        lim = (req_n < 3 ? req_n : 3)
        names = ""
        for (i = 1; i <= lim; i++) names = names (i > 1 ? ", " : "") req_list[i]
        printf "[fluxbench] %d model(s) need requalification: %s\n", req_n, names
      }
      if (cand_n > 0) {
        lim = (cand_n < 3 ? cand_n : 3)
        names = ""
        for (i = 1; i <= lim; i++) names = names (i > 1 ? ", " : "") cand_list[i]
        suffix = (cand_n > 3 ? sprintf(" (+%d more)", cand_n - 3) : "")
        printf "[fluxbench] %d unqualified candidate(s): %s%s\n", cand_n, names, suffix
      }
    }
  ' "$_if_registry" 2>/dev/null) || _if_awk_rc=$?

  if (( _if_awk_rc == 42 )) && command -v python3 &>/dev/null; then
    _if_awareness=$(_FB_REGISTRY_PATH="$_if_registry" python3 -c '
import os, yaml
try:
    with open(os.environ["_FB_REGISTRY_PATH"], encoding="utf-8") as f:
        d = yaml.safe_load(f)
    if not isinstance(d, dict):
        raise SystemExit(0)
    models = d.get("models")
    if not isinstance(models, dict):
        raise SystemExit(0)
    requalify = [str(k) for k, v in models.items() if isinstance(v, dict) and v.get("requalification_needed")]
    if requalify:
        names = ", ".join(requalify[:3])
        print(f"[fluxbench] {len(requalify)} model(s) need requalification: {names}")
    candidates = [
        str(k) for k, v in models.items()
        if isinstance(v, dict) and v.get("status") == "candidate" and not v.get("fluxbench")
    ]
    if candidates:
        names = ", ".join(candidates[:3])
        suffix = f" (+{len(candidates) - 3} more)" if len(candidates) > 3 else ""
        print(f"[fluxbench] {len(candidates)} unqualified candidate(s): {names}{suffix}")
except Exception:
    pass
' 2>/dev/null) || _if_awareness=""
  elif (( _if_awk_rc != 0 )); then
    _if_awareness=""
  fi

  # Write to log file rather than stderr — stderr in SessionStart hooks becomes
  # a session-prefix attachment (~734b/session of envelope overhead). Curious
  # users can `tail ~/.interflux/fluxbench-awareness.log`.
  if [[ -n "$_if_awareness" ]]; then
    _fb_log_dir="${HOME}/.interflux"
    [[ -d "$_fb_log_dir" ]] || mkdir -p "$_fb_log_dir" 2>/dev/null
    TZ=UTC printf -v _fb_ts '%(%FT%TZ)T' -1
    printf '[%s] %s\n' "$_fb_ts" "$_if_awareness" >> "$_fb_log_dir/fluxbench-awareness.log" 2>/dev/null || true
  fi
fi
