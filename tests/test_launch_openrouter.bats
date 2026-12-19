#!/usr/bin/env bats
# Hard Invariant #1 tests for launch-openrouter.sh:
# Must fail closed (exit 78 / EX_CONFIG) with ZERO subprocess dispatch (no node,
# no npm ci/build) and ZERO implicit file fallback (.env / secrets file) unless:
#   1. OPENROUTER_ALLOW_PAID_DISPATCH is strictly "1"
#   2. OPENROUTER_SPEND_CEILING_USD is an explicit finite positive number (> 0)
#   3. OPENROUTER_API_KEY is an explicit printable-ASCII non-placeholder key

bats_require_minimum_version 1.5.0

setup() {
    LAUNCH="$BATS_TEST_DIRNAME/../scripts/launch-openrouter.sh"
    ORIG_HOME="$HOME"
    WORK="$BATS_TEST_TMPDIR/work"
    mkdir -p "$WORK/bin" "$WORK/home" "$WORK/secrets"
    LOG="$WORK/subprocesses.log"
    : >"$LOG"

    cat >"$WORK/bin/node" <<STUB
#!/usr/bin/env bash
echo "node-invoked" >>"$LOG"
if [[ -n "\${OPENROUTER_API_KEY:-}" ]]; then
    echo "stub: node launched with explicit key"
else
    echo "stub: node launched without key"
fi
STUB
    cat >"$WORK/bin/npm" <<STUB
#!/usr/bin/env bash
echo "npm-invoked" >>"$LOG"
exit 99
STUB
    chmod +x "$WORK/bin/node" "$WORK/bin/npm"
    export HOME="$WORK/home"
    export SECRETS_DIR="$WORK/secrets"
    export PATH="$WORK/bin:$PATH"
}

teardown() {
    export HOME="$ORIG_HOME"
}

@test "P1-0: real-looking key alone WITHOUT OPENROUTER_ALLOW_PAID_DISPATCH=1 exits 78 with zero subprocesses" {
    local good_val="sk"'-'"or"'-'"v1"'-'"9a8b7c6d5e4f3a2b1c0d9e8f"
    run env -u OPENROUTER_ALLOW_PAID_DISPATCH OPENROUTER_SPEND_CEILING_USD=1 "OPENROUTER_API_KEY=$good_val" "$LAUNCH"
    [[ "$status" -eq 78 ]]
    [[ ! -s "$LOG" ]]

    local bad_opt
    for bad_opt in "" "0" "true" "yes" " 1 " "1 " "01"; do
        run env "OPENROUTER_ALLOW_PAID_DISPATCH=$bad_opt" OPENROUTER_SPEND_CEILING_USD=1 "OPENROUTER_API_KEY=$good_val" "$LAUNCH"
        [[ "$status" -eq 78 ]]
        [[ ! -s "$LOG" ]]
    done
}

@test "P1-0: key + opt-in WITHOUT finite positive OPENROUTER_SPEND_CEILING_USD exits 78 with zero subprocesses" {
    local good_val="sk"'-'"or"'-'"v1"'-'"9a8b7c6d5e4f3a2b1c0d9e8f"
    run env -u OPENROUTER_SPEND_CEILING_USD OPENROUTER_ALLOW_PAID_DISPATCH=1 "OPENROUTER_API_KEY=$good_val" "$LAUNCH"
    [[ "$status" -eq 78 ]]
    [[ ! -s "$LOG" ]]

    local bad_ceil
    for bad_ceil in "" "0" "0.0" "-5" "NaN" "Infinity" "1e999" "1e-999" " 1 " "1abc" "abc"; do
        run env OPENROUTER_ALLOW_PAID_DISPATCH=1 "OPENROUTER_SPEND_CEILING_USD=$bad_ceil" "OPENROUTER_API_KEY=$good_val" "$LAUNCH"
        [[ "$status" -eq 78 ]]
        [[ ! -s "$LOG" ]]
    done
}

@test "unset OPENROUTER_API_KEY exits 78 with zero node/npm subprocesses" {
    run env -u OPENROUTER_API_KEY OPENROUTER_ALLOW_PAID_DISPATCH=1 OPENROUTER_SPEND_CEILING_USD=1 "$LAUNCH"
    [[ "$status" -eq 78 ]]
    [[ ! -s "$LOG" ]]
}

@test "empty and whitespace-only OPENROUTER_API_KEY exit 78 with zero subprocesses" {
    run env OPENROUTER_ALLOW_PAID_DISPATCH=1 OPENROUTER_SPEND_CEILING_USD=1 OPENROUTER_API_KEY="" "$LAUNCH"
    [[ "$status" -eq 78 ]]
    [[ ! -s "$LOG" ]]

    run env OPENROUTER_ALLOW_PAID_DISPATCH=1 OPENROUTER_SPEND_CEILING_USD=1 OPENROUTER_API_KEY="   	  " "$LAUNCH"
    [[ "$status" -eq 78 ]]
    [[ ! -s "$LOG" ]]
}

@test "IF-1: unexpanded templates (\${...}, \$..., %...%, sk-or-v1-<...>) and NBSP exit 78 before spawning node" {
    local nbsp_key
    nbsp_key=$(printf 'explicit-openrouter\xc2\xa0key-9182736455')
    local bad
    for bad in \
        '${OPENROUTER_API_KEY}' \
        '$OPENROUTER_API_KEY' \
        '{{OPENROUTER_API_KEY}}' \
        '%OPENROUTER_API_KEY%' \
        'sk-or-v1-%OPENROUTER_API_KEY%' \
        '<your-openrouter-key>' \
        'sk-or-v1-<insert-api-key>' \
        "$nbsp_key"; do
        run env LC_ALL=C.UTF-8 OPENROUTER_ALLOW_PAID_DISPATCH=1 OPENROUTER_SPEND_CEILING_USD=1 "OPENROUTER_API_KEY=$bad" "$LAUNCH"
        [[ "$status" -eq 78 ]]
        [[ ! -s "$LOG" ]]
    done
}

@test "placeholder strings and low-entropy keys exit 78 with zero subprocesses and no echo" {
    local bad
    for bad in "changeme" "placeholder" "your_openrouter_api_key_here" "none" "null" "sk-or-v1-..." "sk-or-v1-placeholder-value" "aaaaaaaaaaaaaaaaaaaaaaaa"; do
        run env OPENROUTER_ALLOW_PAID_DISPATCH=1 OPENROUTER_SPEND_CEILING_USD=1 "OPENROUTER_API_KEY=$bad" "$LAUNCH"
        [[ "$status" -eq 78 ]]
        [[ ! -s "$LOG" ]]
        if [[ "$bad" != "placeholder" ]]; then
            [[ "$output" != *"$bad"* ]]
        fi
    done
}

@test "does NOT fall back to secrets file or .env (explicit env key required)" {
    local fake_file_val="explicit"'-'"file"'-'"9182736455"
    local fake_dotenv_val="explicit"'-'"dotenv"'-'"9182736455"
    printf '%s\n' "$fake_file_val" >"$SECRETS_DIR/OPENROUTER_API_KEY"
    printf 'OPENROUTER_API_KEY=%s\n' "$fake_dotenv_val" >"$WORK/.env"
    cd "$WORK"
    run env -u OPENROUTER_API_KEY OPENROUTER_ALLOW_PAID_DISPATCH=1 OPENROUTER_SPEND_CEILING_USD=1 "$LAUNCH"
    [[ "$status" -eq 78 ]]
    [[ ! -s "$LOG" ]]
}

@test "explicit opt-in + finite positive ceiling + valid key passes launcher guard cleanly" {
    # IF-R2-5: Self-contained disposable copy with stub dist/index.js so this
    # test passes on a fresh checkout even when mcp-servers/openrouter-dispatch/dist
    # is absent, without mutating the repository working tree.
    local stage="$WORK/launcher-stage"
    mkdir -p "$stage/scripts" "$stage/mcp-servers/openrouter-dispatch/dist"
    cp "$LAUNCH" "$stage/scripts/launch-openrouter.sh"
    chmod +x "$stage/scripts/launch-openrouter.sh"
    printf '// stub dist/index.js for launcher Bats test\n' >"$stage/mcp-servers/openrouter-dispatch/dist/index.js"

    local good_val="explicit"'-'"openrouter"'-'"9182736455"
    run env OPENROUTER_ALLOW_PAID_DISPATCH=1 OPENROUTER_SPEND_CEILING_USD=1 "OPENROUTER_API_KEY=$good_val" "$stage/scripts/launch-openrouter.sh"
    [[ "$status" -eq 0 ]]
    [[ "$output" == *"stub: node launched with explicit key"* ]]
    [[ "$output" != *"$good_val"* ]]
    grep -q "node-invoked" "$LOG"
    ! grep -q "npm-invoked" "$LOG"
}
