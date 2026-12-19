---
name: aleph-flux
description: Unified multi-agent review and research orchestrator across drive (single-pass review/research), review (multi-track semantic-distance tiers), and melange (adaptive heat-ledger loop); supersedes flux-engine, flux-review-engine, and flux-melange-engine.
---

# Aleph Flux — Unified Multi-Agent Review & Research

Orchestrate scored, multi-agent document/codebase review and exploratory research across three modes — `drive` (default), `review` (multi-track semantic distance), and `melange` (adaptive closed-loop heat ledger) — while loading detailed phase contracts on demand.

## Portable Reasoning Contract

When Clavain is selected, its `config/routing.yaml` and `docs/canon/reasoning-routing.md` govern planning and verdict roles. Pass decision context and actual author identity to:

```bash
ic --json route dispatch --policy=<selected-policy> --role=plan-review \
  --producer-identity=<author> --context-file=<context>
```

- Foundational or consequential plans require an independent frontier model from another provider family.
- Ordinary lens pools keep their category safety floors; quality modes, calibration, and routing overrides cannot lower frontier requirements or erase reviewer independence.
- Dispatch final reviewers through the packaged role wrapper unless the host enforces model and effort, and retain actual model/effort and policy-hash receipts.
- Standalone `interflux` without Clavain reports this contract as unsupported rather than claiming enforcement.

## Mode Selection

| Mode | Entry / Flags | Best For | Detailed Phases |
|---|---|---|---|
| **`drive`** (default) | `/interflux:flux-drive` (`--mode=review`) or `/interflux:flux-research` (`--mode=research`) | Fast single-pass scored triage, parallel review or repo research, and synthesis | [launch](../flux-engine/phases/launch.md), [slicing](../flux-engine/phases/slicing.md), [synthesize](../flux-engine/phases/synthesize.md), [shared-contracts](../flux-engine/phases/shared-contracts.md) |
| **`review`** | `/interflux:flux-review` (`--tracks=auto\|2\|3\|4`, `--quality=balanced\|economy\|max`, `--creative`) | Open-loop fan-out across semantic-distance tiers (adjacent → orthogonal → distant → esoteric) with model-family-weighted convergence | [track-dispatch](../flux-review-engine/phases/track-dispatch.md), [track-synthesis](../flux-review-engine/phases/track-synthesis.md) |
| **`melange`** | `/interflux:flux-melange` (`--goal=...`, `--weights=...`) | Closed-loop adaptive review threading an append-only heat ledger (`DEEPEN`/`FUSE`/`STEER-WIDE`/`PROBE-DISAGREEMENT`), hybrid lens fusion, and Novelty/Risk/Taste scoring | [charter](../flux-melange-engine/phases/charter.md), [seed](../flux-melange-engine/phases/seed.md), [assay](../flux-melange-engine/phases/assay.md), [retarget](../flux-melange-engine/phases/retarget.md), [probe](../flux-melange-engine/phases/probe.md), [verify](../flux-melange-engine/phases/verify.md), [score](../flux-melange-engine/phases/score.md), [synthesize](../flux-melange-engine/phases/synthesize.md) |

Common flags: `--phase=<phase>`, `--quality=balanced|economy|max`, `--interactive` (restores confirmation gates; default auto-proceeds).

## Core Workflow (`drive` Mode)

1. **Resolve Input & Lock Output Dir:** Detect `file`, `directory`, `diff`, or inline `text` (write text to `{OUTPUT_DIR}/input.md`). Resolve `PROJECT_ROOT` (nearest `.git` ancestor) and absolute `OUTPUT_DIR`. Acquire an atomic `.run-{UUID}.lock` directory (auto-suffix `{OUTPUT_DIR}-{UUID}` if another `.run-*.lock` exists) before cleaning stale `.md` files.
2. **Understand & Classify:** Inspect build files and `AGENTS.md`/`CLAUDE.md`, classify project domains, and refresh project agents via `/interflux:flux-gen --mode=skip-existing` (gracefully fall back to core agents on failure).
3. **Triage & Budget:** Score candidate agents from the [agent roster](../flux-engine/references/agent-roster.md) using [scoring examples](../flux-engine/references/scoring-examples.md) and [budget guidance](../flux-engine/references/budget.md). Never eagerly read all agent bodies during triage.
4. **Launch (B2 Routing & Isolation):** Load [launch.md](../flux-engine/phases/launch.md) (and [launch-codex.md](../flux-engine/phases/launch-codex.md) / [cross-ai.md](../flux-engine/phases/cross-ai.md) when cross-model dispatch is selected). Pass `--phase=<phase>` and `CLAVAIN_COMPOSE_PLAN` / `routing_resolve_agents` when Clavain is active.
5. **Expand & React (Before Synthesis):** Load [expansion.md](../flux-engine/phases/expansion.md) whenever Stage 2 candidates exist, and run the default reaction round via [reaction.md](../flux-engine/phases/reaction.md) before synthesis (enabled by default per `config/flux-drive/reaction.yaml`).
6. **Synthesize:** Load [synthesize.md](../flux-engine/phases/synthesize.md) to deduplicate findings by severity and confidence, verify grounding, and emit the structured report.

## Multi-Track (`review`) & Closed-Loop (`melange`) Rules

- **`review` mode:** Resolve config in priority order: CLI flags → `{PROJECT_ROOT}/.claude/flux-review.yaml` → `${CLAUDE_PLUGIN_ROOT}/config/flux-review/defaults.yaml`. Fan out 2–4 tracks via [track-dispatch.md](../flux-review-engine/phases/track-dispatch.md) and merge cross-track convergence via [track-synthesis.md](../flux-review-engine/phases/track-synthesis.md) (weighting agreement by model-family independence).
- **`melange` mode (Artifact Safety):** Use `Write` or `Edit` for every findings, ledger, verification, adjudication, and synthesis file under `docs/research/flux-melange/` so the plugin's `PreToolUse` redaction guard runs — never use Bash redirection or subprocesses to write those artifacts. Dispatch every melange subagent as `interflux:melange-worker` (Read/Grep/Glob/Write/Edit only). Follow [budget-ladder.md](../flux-melange-engine/references/budget-ladder.md), [directive-vocabulary.md](../flux-melange-engine/references/directive-vocabulary.md), [ledger-schema.md](../flux-melange-engine/references/ledger-schema.md), and [fusion.md](../flux-melange-engine/references/fusion.md) (controller heuristics run natively without deprecated optional MCP dependencies).

## Legacy Compatibility

Supersedes `interflux:flux-engine`, `interflux:flux-review-engine`, and `interflux:flux-melange-engine` (kept as transition shims while slash commands and legacy callers migrate).
