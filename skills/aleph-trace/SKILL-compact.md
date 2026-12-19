---
name: aleph-trace
description: Cross-module integration gap tracer over event-bus, contract, and companion-graph edges; supersedes intertrace.
---

# Aleph Trace (Compact)

Trace changed files for a `<bead_id>` (or git diff range) to uncover unverified downstream consumers.

1. **Resolve files:** Run `bd show <bead_id>` from the workspace tracker root and collect files from commits matching `--grep="<bead_id>"` (or a git range fallback).
2. **Resolve libs:** Locate `$INTERTRACE_ROOT` containing `lib/trace-events.sh`, `lib/trace-contracts.sh`, and `lib/trace-companion.sh` (preferring `${CLAUDE_PLUGIN_ROOT}` / `interflux` over legacy `intertrace`; full bash resolver in `SKILL.md`).
3. **Run tracers:** Call `_trace_events_scan`, `_trace_contracts_scan`, and `_trace_companion_scan`.
4. **Rank & report:** Group findings into **P1** (unverified consumers/cursors/edges), **P2** (missing allowlists / partial contracts), and **P3** (undeclared edges / docs).

Supersedes `intertrace`.
