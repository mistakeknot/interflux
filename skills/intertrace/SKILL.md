---
name: intertrace
description: "Cross-module integration gap tracer. Given a bead ID, traces data flows from changed files to find unverified consumer edges. Use after shipping a feature to discover integration gaps."
user_invocable: true
argument-hint: "<bead-id>"
---

# /intertrace — Cross-Module Integration Gap Tracer

Given a shipped feature (bead ID), trace its data flows through the module graph and report unverified consumer edges.

## Input

<intertrace_input> # </intertrace_input>

If no bead ID provided, ask: "Which bead should I trace? Provide a bead ID (e.g., iv-5muhg)."

## Step 1: Resolve Bead to Changed Files

```bash
# Get bead metadata
bd show "<bead_id>"

# Find commits that reference this bead
commits=$(git log --all --oneline --grep="<bead_id>" --format="%H")

# Get changed files from those commits
changed_files=""
for commit in $commits; do
    files=$(git diff-tree --no-commit-id --name-only -r "$commit")
    changed_files="$changed_files\n$files"
done

# Deduplicate
changed_files=$(echo -e "$changed_files" | sort -u | grep -v '^$')
```

If no commits found for the bead ID, tell the user and offer to trace from a git diff range instead.

Display: `Found N files changed across M commits for <bead_id>`

## Step 2: Run Tracers

Source the three tracer libraries and run them. The canonical tracer libraries live inside `interflux` (future `pollard`), with legacy fallback to standalone `intertrace` while installed:
- `${CLAUDE_PLUGIN_ROOT}/lib/trace-events.sh` (or `interverse/interflux/lib/trace-events.sh`; legacy shim: `interverse/intertrace/lib/trace-events.sh`)
- `${CLAUDE_PLUGIN_ROOT}/lib/trace-contracts.sh` (or `interverse/interflux/lib/trace-contracts.sh`; legacy shim: `interverse/intertrace/lib/trace-contracts.sh`)
- `${CLAUDE_PLUGIN_ROOT}/lib/trace-companion.sh` (or `interverse/interflux/lib/trace-companion.sh`; legacy shim: `interverse/intertrace/lib/trace-companion.sh`)

Resolve `INTERTRACE_ROOT` to the first directory containing all three libraries (every `interflux` candidate is checked before any legacy `intertrace` fallback):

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

### 2a: Event Bus Tracer

Source `lib/trace-events.sh` from `$INTERTRACE_ROOT` and call:

```bash
source "$INTERTRACE_ROOT/lib/trace-events.sh"
event_findings=$(_trace_events_scan "$MONOREPO_ROOT" "$changed_files")
```

### 2b: Contract Verifier

```bash
source "$INTERTRACE_ROOT/lib/trace-contracts.sh"
contract_findings=$(_trace_contracts_scan "$MONOREPO_ROOT" "$changed_files")
```

### 2c: Companion Graph Verifier

```bash
source "$INTERTRACE_ROOT/lib/trace-companion.sh"
companion_findings=$(_trace_companion_scan "$MONOREPO_ROOT")
```

## Step 3: Merge and Rank Findings

Combine all findings into a single ranked list using evidence-strength scoring:

**P1 (high confidence gap):**
- Contract declares consumer + zero code evidence (from trace-contracts unverified_consumers)
- Event type emitted + zero cursor registrations (from trace-events with no verified consumers)
- Companion-graph edge + zero import/call evidence (from trace-companion with verified=false)

**P2 (medium confidence):**
- Event type exists + consumer module exists but allowlist missing (trace-events hook_id_allowlist_missing)
- Contract consumer partially verified (some evidence but incomplete)

**P3 (low confidence / docs only):**
- Undeclared edges found in code but not in companion-graph.json (bonus findings)
- Weak grep matches only

## Step 4: Present Report

Display the ranked findings in a clear format:

```
Integration Trace for <bead_id>: <bead_title>

Files traced: N (across M commits)
Tracers run: event-bus, contracts, companion-graph

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
GAPS FOUND: X

P1: <description>
    Source: <which tracer found this>
    Evidence: <what was checked and found missing>
    Impact: <why this matters>

P2: ...

P3: ...
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
```

Then use **AskUserQuestion** with options:
1. "Create beads for P1 gaps" — create feature beads for high-confidence gaps only
2. "Create beads for all gaps" — create beads for every finding
3. "Save report only" — write to docs/traces/ without creating beads

## Step 5: Create Beads (if chosen)

For each gap that should become a bead:

```bash
# Map evidence-strength to priority: P1→P2, P2→P3, P3→P4
# (P1 gaps are important but not urgent — they're latent integration debt, not outages)
case "$evidence_rank" in
    P1) bead_priority=2 ;;
    P2) bead_priority=3 ;;
    P3) bead_priority=4 ;;
esac

new_id=$(bd create \
    --title="Integration gap: <concise description of what's unverified>" \
    --type=bug \
    --priority="$bead_priority" \
    --description="<Full evidence paragraph. Include:
- Which tracer found this (event-bus / contracts / companion-graph)
- What was expected (declared consumer, contract entry, companion edge)
- What was missing (no code evidence, no cursor registration, no hook_id)
- Possible false negative explanation if applicable
- Trace report: docs/traces/YYYY-MM-DD-<bead_id>-trace.md>" \
    2>&1)

# Extract bead ID from output
new_bead_id=$(echo "$new_id" | grep -oP 'iv-[a-z0-9]+')

# Label as intertrace finding and link to source bead
bd update "$new_bead_id" --add-label="source:intertrace" --add-label="trace:$bead_id"
```

**Grouping rules** — don't create one bead per grep miss. Group related findings:
- Same event type with multiple missing consumers → one bead listing all consumers
- Same contract with multiple unverified consumers → one bead
- Multiple P2 findings from the same tracer limitation (e.g., grep pattern misses) → one improvement bead for the tracer itself

**After creating all beads**, display a summary table:

```
Beads created:
  iv-xxx: Integration gap: <title> [P2, source:intertrace]
  iv-yyy: Integration gap: <title> [P3, source:intertrace]

Labeled: source:intertrace, trace:<source_bead_id>
```

Then push beads state:
```bash
bash .beads/push.sh
```

## Step 6: Save Report

Write findings to `docs/traces/YYYY-MM-DD-<bead_id>-trace.md` with the full report including all findings, evidence, and any beads created. If beads were created in Step 5, append a "Created Beads" section to the report listing each bead ID and title.
