#!/usr/bin/env bats
# Behavioral end-to-end tests for Wave 3a folded intertrace tracer libraries (lib/trace-*.sh).

setup() {
    REPO_ROOT="$(cd "${BATS_TEST_DIRNAME}/.." && pwd)"
    TMP_MONO="$(mktemp -d)"
}

teardown() {
    rm -rf "$TMP_MONO"
}

@test "trace-events.sh scans emitted events and verifies cursor + allowlist consumers" {
    mkdir -p "$TMP_MONO/interverse/demo/scripts" "$TMP_MONO/interverse/consumer/hooks" "$TMP_MONO/docs"
    cat > "$TMP_MONO/interverse/demo/scripts/emit.sh" <<'EOF'
#!/usr/bin/env bash
ic events emit "pollard.finding" --payload '{}'
EOF
    cat > "$TMP_MONO/interverse/consumer/hooks/listen.sh" <<'EOF'
#!/usr/bin/env bash
ic events tail --consumer demo-listener # handles pollard.finding
EOF
    cat > "$TMP_MONO/interverse/consumer/hooks/validate.sh" <<'EOF'
#!/usr/bin/env bash
_validate_hook_id() {
    case "$1" in
        other.event) return 0 ;;
        *) return 1 ;;
    esac
}
EOF

    run bash -c '
        set -euo pipefail
        source "$1/lib/trace-events.sh"
        _trace_events_scan "$2" "interverse/demo/scripts/emit.sh"
    ' _ "$REPO_ROOT" "$TMP_MONO"

    [ "$status" -eq 0 ]
    echo "$output" | jq -e 'length == 1' >/dev/null
    echo "$output" | jq -e '.[0].event_type == "pollard.finding"' >/dev/null
    echo "$output" | jq -e '.[0].producer == "interverse/demo/scripts/emit.sh"' >/dev/null
    echo "$output" | jq -e 'any(.[0].consumers[]; .evidence_type == "cursor_registration" and .verified == true)' >/dev/null
    echo "$output" | jq -e 'any(.[0].consumers[]; .evidence_type == "hook_id_allowlist_missing" and .verified == false)' >/dev/null
}

@test "trace-contracts.sh separates verified vs unverified declared consumers" {
    mkdir -p "$TMP_MONO/docs" "$TMP_MONO/interverse/interflux/scripts" "$TMP_MONO/interverse/interwatch/scripts"
    cat > "$TMP_MONO/docs/contract-ownership.md" <<'EOF'
## CLI Output Contracts

| Command | Schema | Owner | Consumers | Stability |
|---|---|---|---|---|
| `pollard check` | `pollard/0.1` | interflux | Interflux, Interwatch | stable |

## Event Payload Contracts
EOF
    cat > "$TMP_MONO/interverse/interflux/scripts/use.sh" <<'EOF'
#!/usr/bin/env bash
# consumes pollard check output
echo "pollard check"
EOF

    run bash -c '
        set -euo pipefail
        source "$1/lib/trace-contracts.sh"
        _trace_contracts_scan "$2" "interverse/interflux/scripts/use.sh"
    ' _ "$REPO_ROOT" "$TMP_MONO"

    [ "$status" -eq 0 ]
    echo "$output" | jq -e 'length == 1' >/dev/null
    echo "$output" | jq -e '.[0].contract == "pollard check"' >/dev/null
    echo "$output" | jq -e '.[0].verified_consumers | length == 1' >/dev/null
    echo "$output" | jq -e '.[0].verified_consumers[0].consumer == "Interflux"' >/dev/null
    echo "$output" | jq -e '.[0].unverified_consumers | length == 1' >/dev/null
    echo "$output" | jq -e '.[0].unverified_consumers[0].consumer == "Interwatch"' >/dev/null
}

@test "trace-companion.sh verifies wired vs unwired companion-graph edges" {
    mkdir -p "$TMP_MONO/docs" "$TMP_MONO/interverse/alpha" "$TMP_MONO/interverse/beta" "$TMP_MONO/interverse/gamma"
    cat > "$TMP_MONO/interverse/alpha/run.sh" <<'EOF'
#!/usr/bin/env bash
# delegates to beta
echo "beta"
EOF
    cat > "$TMP_MONO/docs/companion-graph.json" <<'EOF'
{
  "edges": [
    {"from": "alpha", "to": "beta", "relationship": "delegates", "benefit": "review"},
    {"from": "alpha", "to": "gamma", "relationship": "notifies", "benefit": "audit"}
  ]
}
EOF

    run bash -c '
        set -euo pipefail
        source "$1/lib/trace-companion.sh"
        _trace_companion_scan "$2"
    ' _ "$REPO_ROOT" "$TMP_MONO"

    [ "$status" -eq 0 ]
    echo "$output" | jq -e 'length == 2' >/dev/null
    echo "$output" | jq -e '.[0].from == "alpha" and .[0].to == "beta" and .[0].verified == true' >/dev/null
    echo "$output" | jq -e '.[1].from == "alpha" and .[1].to == "gamma" and .[1].verified == false' >/dev/null
}
