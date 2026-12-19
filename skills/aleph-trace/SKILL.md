---
name: aleph-trace
description: Cross-module integration gap tracer — given a bead ID or git range, traces event-bus, contract, and companion-graph edges to surface unverified consumers; supersedes intertrace.
---

# Aleph Trace — Cross-Module Integration Gap Tracer

Trace data flows from changed files (resolved from a Beads issue ID or git range) across the module graph to surface unverified consumer edges.

## Step 1: Resolve Bead or Git Range to Changed Files

Run `bd` from the workspace tracker root (Dolt/`bd` 1.1+):

```bash
bd show "<bead_id>"
commits=$(git log --all --grep="<bead_id>" --format="%H")
changed_files=$(for c in $commits; do git diff-tree --no-commit-id --name-only -r "$c"; done | sort -u | grep -v '^$')
```

If no commits match `<bead_id>`, offer to trace from an explicit git diff range (`git diff --name-only <base>..<head>`). Report `Found N files across M commits`.

## Step 2: Resolve `INTERTRACE_ROOT` & Run Deterministic Tracers

Resolve `INTERTRACE_ROOT` to the first directory containing all three libraries (`lib/trace-events.sh`, `lib/trace-contracts.sh`, `lib/trace-companion.sh`), checking `interflux` before any legacy `intertrace` fallback:

```bash
INTERTRACE_ROOT=""
_plugin_root="$( (set +u; printf '%s' "${CLAUDE_PLUGIN_ROOT}") )"

_append_cache_candidates() {
    local _base="$1"
    [[ -n "$_base" && -d "$_base" ]] || return 0
    _intertrace_candidates+=("$_base")
    local -a _rel_names=() _other_names=()
    local _entry _name
    while IFS= read -r _entry; do
        [[ -n "$_entry" ]] || continue
        _name="$(basename "$_entry")"
        if [[ "$_name" =~ ^[0-9]+(\.[0-9]+)*$ ]]; then
            _rel_names+=("$_name")
        else
            _other_names+=("$_name")
        fi
    done < <(find -H "$_base" -mindepth 1 -maxdepth 1 \( -type d -o -type l \) 2>/dev/null)
    if [[ ${#_rel_names[@]} -gt 0 ]]; then
        while IFS= read -r _name; do
            [[ -n "$_name" ]] && _intertrace_candidates+=("$_base/$_name")
        done < <(printf '%s\n' "${_rel_names[@]}" | LC_ALL=C sort -Vr)
    fi
    if [[ ${#_other_names[@]} -gt 0 ]]; then
        while IFS= read -r _name; do
            [[ -n "$_name" ]] && _intertrace_candidates+=("$_base/$_name")
        done < <(printf '%s\n' "${_other_names[@]}" | LC_ALL=C sort)
    fi
}

_intertrace_candidates=()
[[ -n "$_plugin_root" ]] && _intertrace_candidates+=("$_plugin_root")
[[ -n "${MONOREPO_ROOT:-}" ]] && _intertrace_candidates+=("$MONOREPO_ROOT/interverse/interflux")
[[ -n "${HOME:-}" ]] && _append_cache_candidates "$HOME/.claude/plugins/cache/interagency-marketplace/interflux"
[[ -n "${MONOREPO_ROOT:-}" ]] && _intertrace_candidates+=("$MONOREPO_ROOT/interverse/intertrace")
[[ -n "${HOME:-}" ]] && _append_cache_candidates "$HOME/.claude/plugins/cache/interagency-marketplace/intertrace"

for candidate in "${_intertrace_candidates[@]}"; do
    [[ -n "$candidate" ]] || continue
    if [[ -f "$candidate/lib/trace-events.sh" && -f "$candidate/lib/trace-contracts.sh" && -f "$candidate/lib/trace-companion.sh" ]]; then
        INTERTRACE_ROOT="$candidate"
        break
    fi
done
[[ -n "$INTERTRACE_ROOT" ]] || { echo "Error: intertrace libraries not found" >&2; exit 1; }
```

Source and execute all three tracers:

```bash
source "$INTERTRACE_ROOT/lib/trace-events.sh"
event_findings=$(_trace_events_scan "$MONOREPO_ROOT" "$changed_files")

source "$INTERTRACE_ROOT/lib/trace-contracts.sh"
contract_findings=$(_trace_contracts_scan "$MONOREPO_ROOT" "$changed_files")

source "$INTERTRACE_ROOT/lib/trace-companion.sh"
companion_findings=$(_trace_companion_scan "$MONOREPO_ROOT")
```

## Step 3: Rank & Report Findings

Merge and deduplicate findings by evidence strength:
- **P1 (high confidence gap):** Contract declares consumer with zero code evidence; emitted event has zero cursor registrations; companion-graph edge has `verified=false`.
- **P2 (medium confidence):** Consumer exists but allowlist missing (`hook_id_allowlist_missing`), or partial contract verification.
- **P3 (low confidence / docs):** Undeclared code edges missing from `companion-graph.json`, or weak text matches.

Output: bead title/ID, files & commits traced, tracers executed, and grouped `P1`/`P2`/`P3` gaps with source tracer, evidence checked, and impact.

## Legacy Compatibility

Supersedes `interflux:intertrace` and standalone `intertrace:intertrace`.
