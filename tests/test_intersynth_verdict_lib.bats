#!/usr/bin/env bats
# Behavioral end-to-end tests for Wave 3b folded intersynth verdict library (lib/lib-verdict.sh)
# and interdeep opt-in offline MCP launcher (scripts/launch-interdeep.sh).

setup() {
    REPO_ROOT="$(cd "${BATS_TEST_DIRNAME}/.." && pwd)"
    TMP_WORK="$(mktemp -d)"
    VERDICT_LIB="$REPO_ROOT/lib/lib-verdict.sh"
    LAUNCH_INTERDEEP="$REPO_ROOT/scripts/launch-interdeep.sh"
    TEST_SESSION_ID="bats-verdict-$$-${BATS_TEST_NUMBER}"
}

teardown() {
    rm -rf "$TMP_WORK"
    rm -f "/tmp/intersynth-bead-map-${TEST_SESSION_ID}.json"
}

@test "lib-verdict.sh passes bash -n, enforces idempotency guard, handles inherited guard env, and preserves shell options" {
    run bash -n "$VERDICT_LIB"
    [ "$status" -eq 0 ]

    # Normal double-source: options preserved + include guard actually skips redefinition
    run bash -c '
        set +e +u
        before="$-"
        source "$1" || exit 1
        verdict_init() { echo "CANARY_KEPT"; }
        source "$1" || exit 1
        after="$-"
        [[ "$before" == "$after" ]] || exit 1
        [[ "${_LIB_VERDICT_LOADED:-}" == "1" ]] || exit 1
        [[ "$(verdict_init)" == "CANARY_KEPT" ]] || exit 1
        for fn in verdict_init verdict_write verdict_read verdict_parse_all \
                  verdict_count_by_status verdict_get_attention verdict_clean \
                  verdict_total_tokens verdict_auto_create_beads; do
            declare -F "$fn" >/dev/null || exit 1
        done
    ' _ "$VERDICT_LIB"
    [ "$status" -eq 0 ]

    # P3-1: Inherited _LIB_VERDICT_LOADED=1 from parent env must STILL define functions
    run env _LIB_VERDICT_LOADED=1 bash -c '
        set -euo pipefail
        source "$1"
        declare -F verdict_write >/dev/null
        declare -F verdict_read >/dev/null
    ' _ "$VERDICT_LIB"
    [ "$status" -eq 0 ]
}

@test "verdict_init creates VERDICT_DIR and appends .clavain/verdicts/ to .gitignore idempotently" {
    mkdir -p "$TMP_WORK/repo"
    git -C "$TMP_WORK/repo" init --quiet
    printf 'node_modules/\n' > "$TMP_WORK/repo/.gitignore"

    run bash -c '
        set -euo pipefail
        cd "$1"
        source "$2"
        verdict_init
        verdict_init
        [[ -d ".clavain/verdicts" ]]
        count="$(grep -cxF ".clavain/verdicts/" .gitignore)"
        [[ "$count" -eq 1 ]]
    ' _ "$TMP_WORK/repo" "$VERDICT_LIB"
    [ "$status" -eq 0 ]
}

@test "verdict_write writes canonical 9-field JSON atomically, honors umask, and rejects unsafe agent names" {
    run bash -c '
        set -euo pipefail
        umask 0022
        export CLAVAIN_VERDICT_DIR="$1/verdicts"
        source "$2"
        verdict_write "fd-safety" "verdict" "NEEDS_ATTENTION" "sonnet" \
            "Found missing auth check" "$1/verdicts/fd-safety.md" \
            "[\"auth.py\"]" 2 14500
        [[ -f "$CLAVAIN_VERDICT_DIR/fd-safety.json" ]]
        # P3-2: Respects umask 0022 -> 644
        [[ "$(python3 -c "import os, sys; print(oct(os.stat(sys.argv[1]).st_mode & 0o777)[2:])" "$CLAVAIN_VERDICT_DIR/fd-safety.json")" == "644" ]]
        # No stray atomic temp files remain
        ! compgen -G "$CLAVAIN_VERDICT_DIR/.*.json.tmp*" >/dev/null
        jq -e "
            .type == \"verdict\" and
            .status == \"NEEDS_ATTENTION\" and
            .model == \"sonnet\" and
            .summary == \"Found missing auth check\" and
            .detail_path == \"$1/verdicts/fd-safety.md\" and
            .files_changed == [\"auth.py\"] and
            .findings_count == 2 and
            .tokens_spent == 14500 and
            (.timestamp | test(\"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$\"))
        " "$CLAVAIN_VERDICT_DIR/fd-safety.json" >/dev/null

        # N-2: True atomic mv replaces the inode AND keeps an already-open reader seeing the old content
        old_inode="$(python3 -c "import os, sys; print(os.stat(sys.argv[1]).st_ino)" "$CLAVAIN_VERDICT_DIR/fd-safety.json")"
        exec 7< "$CLAVAIN_VERDICT_DIR/fd-safety.json"
        verdict_write "fd-safety" "verdict" "NEEDS_ATTENTION" "sonnet" \
            "Updated atomically" "$1/verdicts/fd-safety.md" "[\"auth.py\"]" 2 14500
        new_inode="$(python3 -c "import os, sys; print(os.stat(sys.argv[1]).st_ino)" "$CLAVAIN_VERDICT_DIR/fd-safety.json")"
        [[ "$old_inode" != "$new_inode" ]]
        old_from_fd="$(cat <&7)"
        exec 7<&-
        printf "%s\n" "$old_from_fd" | jq -e ".summary == \"Found missing auth check\"" >/dev/null
        jq -e ".summary == \"Updated atomically\"" "$CLAVAIN_VERDICT_DIR/fd-safety.json" >/dev/null

        # Atomic-write failure proof: failed jq write MUST leave existing verdict file byte-for-byte intact
        before_sha="$(sha256sum "$CLAVAIN_VERDICT_DIR/fd-safety.json" | awk "{print \$1}")"
        if verdict_write "fd-safety" "verdict" "CLEAN" "sonnet" "corrupt" "$1/verdicts/fd-safety.md" "not-valid-json" 0 0 2>/dev/null; then
            echo "expected invalid --argjson to fail" >&2
            exit 1
        fi
        after_sha="$(sha256sum "$CLAVAIN_VERDICT_DIR/fd-safety.json" | awk "{print \$1}")"
        [[ "$before_sha" == "$after_sha" ]]
        ! compgen -G "$CLAVAIN_VERDICT_DIR/.*.json.tmp*" >/dev/null
    ' _ "$TMP_WORK" "$VERDICT_LIB"
    [ "$status" -eq 0 ]

    # P3-4: Reject traversal, hidden dot-names, empty name, and control characters without exiting caller shell
    run bash -c '
        set -uo pipefail
        export CLAVAIN_VERDICT_DIR="$1/verdicts"
        source "$2"
        for bad in "../escape" "dir/agent" ".." "." ".hid" "" $'"'"'bad\nname'"'"'; do
            if verdict_write "$bad" "verdict" "CLEAN" "haiku" "bad" 2>/dev/null; then
                echo "expected rejection for: $bad" >&2
                exit 1
            fi
        done
        echo "ALL_REJECTED_CLEANLY"
    ' _ "$TMP_WORK" "$VERDICT_LIB"
    [ "$status" -eq 0 ]
    [[ "$output" == *"ALL_REJECTED_CLEANLY"* ]]
}

@test "verdict_read rejects path traversal, hidden names, empty names, and control chars even when target exists" {
    mkdir -p "$TMP_WORK/verdicts"
    printf '{"status":"CLEAN","model":"sonnet","summary":"SECRET_OUTSIDE"}\n' > "$TMP_WORK/escape.json"
    printf '{"status":"CLEAN","model":"sonnet","summary":"HIDDEN"}\n' > "$TMP_WORK/verdicts/.hid.json"

    run bash -c '
        set -uo pipefail
        export CLAVAIN_VERDICT_DIR="$1/verdicts"
        source "$2"
        for bad in "../escape" "dir/agent" ".." "." ".hid" "" $'"'"'bad\nname'"'"'; do
            if out="$(verdict_read "$bad" 2>/dev/null)"; then
                echo "verdict_read unexpectedly succeeded for [$bad]: $out" >&2
                exit 1
            fi
        done
        echo "READ_GUARD_OK"
    ' _ "$TMP_WORK" "$VERDICT_LIB"
    [ "$status" -eq 0 ]
    [[ "$output" == *"READ_GUARD_OK"* ]]
}

@test "verdict_read, verdict_parse_all, verdict_count_by_status, verdict_get_attention, verdict_total_tokens, and verdict_clean work under set -euo pipefail" {
    run bash -c '
        set -euo pipefail
        export CLAVAIN_VERDICT_DIR="$1/verdicts"
        source "$2"

        # Empty directory behavior
        [[ "$(verdict_count_by_status)" == "0 verdicts" ]]
        [[ "$(verdict_total_tokens)" == "0" ]]
        [[ -z "$(verdict_parse_all)" ]]
        [[ -z "$(verdict_get_attention)" ]]
        ! verdict_read "missing-agent"

        # Write mixed verdicts
        verdict_write "fd-architecture" "verdict" "CLEAN" "sonnet" "No structural issues" "$1/verdicts/fd-architecture.md" "[]" 0 12000
        verdict_write "fd-correctness" "verdict" "CLEAN" "sonnet" "Transactions safe" "$1/verdicts/fd-correctness.md" "[]" 0 8000
        verdict_write "fd-safety" "verdict" "NEEDS_ATTENTION" "sonnet" "Missing token check" "$1/verdicts/fd-safety.md" "[\"api.py\"]" 3 15000
        verdict_write "fd-systems" "verdict" "FAILED" "haiku" "Timed out" "$1/verdicts/fd-systems.md" "[]" 1 2500

        # P2-1 + P3-3: Broken JSON + octal-looking tokens_spent ("08", "09") tolerated under set -euo pipefail
        printf "{invalid json\n" > "$CLAVAIN_VERDICT_DIR/broken.json"
        printf "{\"status\":\"CLEAN\",\"tokens_spent\":\"08\"}\n" > "$CLAVAIN_VERDICT_DIR/octal-a.json"
        printf "{\"status\":\"CLEAN\",\"tokens_spent\":\"09\"}\n" > "$CLAVAIN_VERDICT_DIR/octal-b.json"

        tab="$(printf "\t")"

        # verdict_read
        read_out="$(verdict_read "fd-safety")"
        [[ "$read_out" == "NEEDS_ATTENTION${tab}sonnet${tab}Missing token check" ]]

        # verdict_parse_all MUST exit 0 directly (not just in $()) even with broken JSON under set -euo pipefail
        verdict_parse_all > "$1/parsed.out"
        parsed="$(cat "$1/parsed.out")"
        printf "%s\n" "$parsed" | grep -qF "CLEAN${tab}fd-architecture${tab}No structural issues"
        printf "%s\n" "$parsed" | grep -qF "NEEDS_ATTENTION${tab}fd-safety${tab}Missing token check"

        # verdict_count_by_status
        counts="$(verdict_count_by_status)"
        [[ "$counts" == "4 CLEAN, 1 NEEDS_ATTENTION, 1 FAILED" ]]

        # verdict_get_attention
        attn="$(verdict_get_attention)"
        [[ "$(printf "%s\n" "$attn" | wc -l)" -eq 2 ]]
        printf "%s\n" "$attn" | grep -qF "fd-safety${tab}3${tab}$1/verdicts/fd-safety.md"
        printf "%s\n" "$attn" | grep -qF "fd-systems${tab}1${tab}$1/verdicts/fd-systems.md"

        # verdict_total_tokens: 12000+8000+15000+2500 + 8 + 9 = 37517
        printf "{\"status\":\"CLEAN\",\"tokens_spent\":\"nan\"}\n" > "$CLAVAIN_VERDICT_DIR/corrupt-tok.json"
        [[ "$(verdict_total_tokens)" == "37517" ]]

        # verdict_clean removes verdict JSON and temp files only
        printf "keep\n" > "$CLAVAIN_VERDICT_DIR/notes.md"
        printf "{}\n" > "$CLAVAIN_VERDICT_DIR/.stale.json.tmp.123"
        verdict_clean
        [[ ! -f "$CLAVAIN_VERDICT_DIR/fd-safety.json" ]]
        ! compgen -G "$CLAVAIN_VERDICT_DIR/*.json" >/dev/null
        ! compgen -G "$CLAVAIN_VERDICT_DIR/.*.json.tmp*" >/dev/null
        [[ -f "$CLAVAIN_VERDICT_DIR/notes.md" ]]
    ' _ "$TMP_WORK" "$VERDICT_LIB"
    [ "$status" -eq 0 ]
}

@test "verdict_auto_create_beads is opt-in and deduplicates per session and open beads" {
    mkdir -p "$TMP_WORK/bin"
    cat > "$TMP_WORK/bin/bd" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$BD_LOG"
case "${1:-}" in
    list)
        printf '%s\n' "${BD_LIST_JSON:-[]}"
        ;;
    create)
        echo "Created iv-demo123"
        ;;
esac
STUB
    chmod +x "$TMP_WORK/bin/bd"

    # Default (opt-out): must not call bd at all
    run bash -c '
        set -euo pipefail
        export PATH="$1/bin:$PATH"
        export BD_LOG="$1/bd-optout.log"
        export CLAVAIN_VERDICT_DIR="$1/verdicts"
        export CLAUDE_SESSION_ID="$3"
        unset INTERSYNTH_AUTO_BEAD
        source "$2"
        verdict_write "fd-safety" "verdict" "NEEDS_ATTENTION" "sonnet" "Critical auth bypass in handler"
        verdict_auto_create_beads
        [[ ! -f "$BD_LOG" ]]
    ' _ "$TMP_WORK" "$VERDICT_LIB" "$TEST_SESSION_ID"
    [ "$status" -eq 0 ]

    # Opt-in (INTERSYNTH_AUTO_BEAD=true): creates once, skips CLEAN, deduplicates re-invocation
    run bash -c '
        set -euo pipefail
        export PATH="$1/bin:$PATH"
        export BD_LOG="$1/bd-optin.log"
        export BD_LIST_JSON="[]"
        export CLAVAIN_VERDICT_DIR="$1/verdicts"
        export CLAUDE_SESSION_ID="$3"
        export INTERSYNTH_AUTO_BEAD=true
        source "$2"
        verdict_write "fd-architecture" "verdict" "CLEAN" "sonnet" "Clean architecture"
        verdict_write "fd-safety" "verdict" "NEEDS_ATTENTION" "sonnet" "Critical auth bypass in handler"
        verdict_auto_create_beads
        verdict_auto_create_beads
        create_calls="$(grep -c "^create " "$BD_LOG")"
        [[ "$create_calls" -eq 1 ]]
        jq -e ".[\"fd-safety\"] == \"iv-demo123\"" "/tmp/intersynth-bead-map-${CLAUDE_SESSION_ID}.json" >/dev/null
    ' _ "$TMP_WORK" "$VERDICT_LIB" "$TEST_SESSION_ID"
    [ "$status" -eq 0 ]
}

@test "launch-interdeep.sh enforces strict INTERDEEP_ALLOW_MCP=1 gate, blocks CWD hijacking, selects .venv, probes deps, and exports CA bundle" {
    run bash -n "$LAUNCH_INTERDEEP"
    [ "$status" -eq 0 ]
    [ -x "$LAUNCH_INTERDEEP" ]

    mkdir -p "$TMP_WORK/fakebin"
    cat > "$TMP_WORK/fakebin/tripwire-py" <<'STUB'
#!/usr/bin/env bash
touch "$PY_TRIPWIRE"
exit 0
STUB
    chmod +x "$TMP_WORK/fakebin/tripwire-py"

    # P2-1: Every non-"1" opt-in value MUST exit 78 without invoking Python
    run env -u INTERDEEP_ALLOW_MCP PY_TRIPWIRE="$TMP_WORK/py-ran" INTERDEEP_PYTHON="$TMP_WORK/fakebin/tripwire-py" "$LAUNCH_INTERDEEP"
    [ "$status" -eq 78 ]
    [ ! -e "$TMP_WORK/py-ran" ]

    for bad_val in "" "0" "false" "true" " 1" "01" '${INTERDEEP_ALLOW_MCP}'; do
        run env "INTERDEEP_ALLOW_MCP=$bad_val" PY_TRIPWIRE="$TMP_WORK/py-ran" INTERDEEP_PYTHON="$TMP_WORK/fakebin/tripwire-py" "$LAUNCH_INTERDEEP"
        [ "$status" -eq 78 ]
        [ ! -e "$TMP_WORK/py-ran" ]
    done

    # P1-1 + N-1: Hostile mcp.py in user's current working directory MUST NEVER execute
    # (including under empty/relative inherited PYTHONPATH values like ':/nonexist', '/nonexist:', '.', '/a::/b')
    mkdir -p "$TMP_WORK/hostile-cwd"
    cat > "$TMP_WORK/hostile-cwd/mcp.py" <<EOF
from pathlib import Path
Path("$TMP_WORK/cwd-hijacked").write_text("pwned")
raise SystemExit(0)
EOF
    run bash -c '
        cd "$1"
        env -u INTERDEEP_PYTHON -u PYTHONPATH INTERDEEP_ALLOW_MCP=1 "$2"
    ' _ "$TMP_WORK/hostile-cwd" "$LAUNCH_INTERDEEP"
    [ ! -e "$TMP_WORK/cwd-hijacked" ]

    for bad_pp in "" ":" ":/nonexist" "/nonexist:" "/nonexist::/other" "." "./sub" "rel/path"; do
        run bash -c '
            cd "$1"
            env -u INTERDEEP_PYTHON INTERDEEP_ALLOW_MCP=1 "PYTHONPATH=$3" "$2"
        ' _ "$TMP_WORK/hostile-cwd" "$LAUNCH_INTERDEEP" "$bad_pp"
        [ ! -e "$TMP_WORK/cwd-hijacked" ]
    done

    # P2-1: Real dependency probe rejects Python that has mcp but lacks trafilatura (catches import-sys downgrade)
    mkdir -p "$TMP_WORK/partial-deps"
    printf 'pass\n' > "$TMP_WORK/partial-deps/mcp.py"
    REAL_PY="$(command -v python3)"
    run env INTERDEEP_ALLOW_MCP=1 INTERDEEP_PYTHON="$REAL_PY" PYTHONPATH="$TMP_WORK/partial-deps" "$LAUNCH_INTERDEEP"
    [ "$status" -eq 78 ]
    [[ "$output" == *"cannot import required packages"* ]]

    # Opt-in enabled but deps missing -> exit 78 AND tripwire uv/pip never called
    cat > "$TMP_WORK/fakebin/uv" <<'STUB'
#!/usr/bin/env bash
touch "$TRIPWIRE"
exit 99
STUB
    chmod +x "$TMP_WORK/fakebin/uv"
    cat > "$TMP_WORK/fakebin/python3" <<'STUB'
#!/usr/bin/env bash
exit 1
STUB
    chmod +x "$TMP_WORK/fakebin/python3"

    run env -u INTERDEEP_PYTHON INTERDEEP_ALLOW_MCP=1 TRIPWIRE="$TMP_WORK/uv-ran" PATH="$TMP_WORK/fakebin:/usr/bin:/bin" "$LAUNCH_INTERDEEP"
    [ "$status" -eq 78 ]
    [ ! -e "$TMP_WORK/uv-ran" ]
    [[ "$output" == *"never auto-installs"* ]]

    # P2-1: Pre-provisioned .venv candidate is selected when INTERDEEP_PYTHON unset and system python3 lacks deps
    mkdir -p "$TMP_WORK/venv-plugin/scripts" "$TMP_WORK/venv-plugin/mcp-servers/interdeep/src/interdeep" "$TMP_WORK/venv-plugin/mcp-servers/interdeep/.venv/bin"
    cp "$LAUNCH_INTERDEEP" "$TMP_WORK/venv-plugin/scripts/launch-interdeep.sh"
    cat > "$TMP_WORK/venv-plugin/mcp-servers/interdeep/.venv/bin/python" <<'STUB'
#!/usr/bin/env bash
if [[ "${1:-}" == "-P" && "${2:-}" == "-c" ]]; then
    exit 0
fi
printf 'venv_ok|args=%s|safepath=%s|pw=%s|ssl=%s|req=%s|pp=%s\n' \
    "$*" "${PYTHONSAFEPATH:-}" "${PLAYWRIGHT_BROWSERS_PATH:-}" \
    "${SSL_CERT_FILE:-}" "${REQUESTS_CA_BUNDLE:-}" "${PYTHONPATH:-}"
STUB
    chmod +x "$TMP_WORK/venv-plugin/mcp-servers/interdeep/.venv/bin/python"

    run env -u INTERDEEP_PYTHON -u SSL_CERT_FILE -u REQUESTS_CA_BUNDLE INTERDEEP_ALLOW_MCP=1 PATH="$TMP_WORK/fakebin:/usr/bin:/bin" "$TMP_WORK/venv-plugin/scripts/launch-interdeep.sh" --probe-arg
    [ "$status" -eq 0 ]
    [[ "$output" == *"venv_ok|args=-P -m interdeep.server --probe-arg|safepath=1|pw=0|"* ]]
    [[ "$output" == *"mcp-servers/interdeep/src"* ]]
    if [[ -f /etc/ssl/certs/ca-certificates.crt ]]; then
        [[ "$output" == *"ssl=/etc/ssl/certs/ca-certificates.crt|req=/etc/ssl/certs/ca-certificates.crt|"* ]]
    fi
}
