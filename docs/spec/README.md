# Flux-Drive Protocol Specification

**Version:** 1.0.0
**Status:** Reference Architecture
**Reference Implementation:** [interflux](https://github.com/interflux) (Claude Code plugin)

---

## What this Is

Flux-drive is a **domain-aware multi-agent review protocol**: an algorithm for triaging, launching, and synthesizing parallel specialized reviews of documents, codebases, and diffs. This specification extracts the abstract protocol from the interflux reference implementation into standalone, framework-agnostic documents.

The protocol separates **static triage** (which agents are relevant?) from **dynamic expansion** (do early results justify more agents?) and uses **structured output contracts** to enable synthesis without parsing free-form prose.

## Audience

This spec serves two audiences:

- **AI tool developers** building multi-agent review systems: in any framework (Claude Code plugins, VS Code extensions, custom CLIs, API-based pipelines). The spec is framework-agnostic; interflux-specific details are confined to "interflux Reference" sections in each document.

- **interflux/Clavain contributors** extending the existing system. The spec clarifies what the protocol requires vs. what the implementation happens to do, making it safer to modify without breaking the contract.

## Documents

### Core (Required)

| Document | Lines | Description |
|----------|-------|-------------|
| [core/protocol.md](core/protocol.md) | 595 | The 3-phase review lifecycle: triage → launch → synthesize. Input classification, workspace derivation, phase entry/exit conditions. |
| [core/scoring.md](core/scoring.md) | 375 | Agent selection algorithm: base_score (0-3) + domain_boost (0-2) + project_bonus (0-1) + domain_agent (0-1). Pre-filtering, dynamic slot ceiling, stage assignment. |
| [core/staging.md](core/staging.md) | 267 | Two-stage dispatch: Stage 1 (immediate, high-confidence) + Stage 2 (conditional, based on findings). Adjacency maps, expansion scoring, threshold decision. |
| [core/synthesis.md](core/synthesis.md) | 381 | Findings aggregation: index parsing, deduplication, convergence tracking, verdict computation, structured output (findings.json). |

### Contracts (Required)

| Document | Lines | Description |
|----------|-------|-------------|
| [contracts/findings-index.md](contracts/findings-index.md) | 133 | Structured agent output: `SEVERITY \| ID \| "Section" \| Title` + `Verdict: safe\|needs-changes\|risky`. The machine-readable interface between agents and orchestrator. |
| [contracts/completion-signal.md](contracts/completion-signal.md) | 107 | How agents signal completion: `.partial` → sentinel → rename. Timeout handling, error stubs, partial results. |
| [contracts/synthesis-delegation.md](contracts/synthesis-delegation.md) | 256 | How the host delegates synthesis to intersynth: input params, output filenames, `synthesis_protocol_version`, and the mandatory degraded host fallback when the synthesizer is unavailable. |
| [contracts/pollard-0.1.md](contracts/pollard-0.1.md) | ~80 | Read-only claim-to-outcome companion contract (`pollard/0.1`) and offline deterministic validator invariants (`scripts/pollard_validate.py`). |
| [contracts/pollard-0.2.md](contracts/pollard-0.2.md) | ~105 | Simplified brief-first claim-to-outcome companion contract (`pollard/0.2`): atomic claims, optional check-backed counters, dropped confidence, repo-level `origin_id`, declared `sources_root`, direct git-commit verification, mandatory `limits[]`, and `next_checks[]`. |
| [contracts/pollard-skaffen-feedback-0.1.md](contracts/pollard-skaffen-feedback-0.1.md) | ~110 | Read-only feedback contract (`pollard-skaffen-feedback/0.1`) governing how approved, attributable `Alephspect` summaries of Skaffen trajectories feed Pollard / `FluxBench` evaluation with zero raw-trace ingestion and fail-closed coverage/bias thresholds. |

### Extensions (Optional)

| Document | Lines | Description |
|----------|-------|-------------|
| [extensions/domain-detection.md](extensions/domain-detection.md) | 168 | Project classification via weighted signal scoring (directories, files, frameworks, keywords). Multi-domain support, caching, staleness detection. |
| [extensions/knowledge-lifecycle.md](extensions/knowledge-lifecycle.md) | 141 | Review memory: knowledge accumulation, provenance tracking (independent vs. primed), temporal decay (10 reviews), sanitization. |
| [extensions/reaction-round.md](extensions/reaction-round.md) | ~60 | Phase 2.5 inter-agent critique: convergence gate, discourse topology, fixative, sycophancy/hearsay detection, budget cap. |
| [extensions/budget-system.md](extensions/budget-system.md) | ~60 | Token budget enforcement: per-type budgets, historical cost estimation, billing vs total token split, reaction cap. |
| [extensions/cross-model-dispatch.md](extensions/cross-model-dispatch.md) | ~55 | Evidence-proportional model tier routing: expansion score → tier, safety floors, downgrade caps, shadow/enforce modes. |
| [extensions/agent-dropout.md](extensions/agent-dropout.md) | ~45 | Redundancy filter: domain convergence + adjacency saturation scoring, exempt agents, advisory-only pruning. |
| [extensions/phase-review.md](extensions/phase-review.md) | ~165 | **Draft proposal.** Advisory cognitive review at brainstorm→PRD→plan transitions: caller-owned triggering, `--profile=phase-review`, prior-phase dedup, `phase_review` output block. |

### Host / adapter doctrine (Informational)

| Document | Description |
|----------|-------------|
| [athenverse-adapters.md](athenverse-adapters.md) | Boundary doctrine for Hermes-specialized Athenverse adapters over canonical Interverse capabilities. |
| [athenflux-adapter-spec.md](athenflux-adapter-spec.md) | Draft companion spec for the Hermes-native `Athenflux` adapter over canonical `interflux`. |

## Conformance levels

An implementation can claim conformance at three levels:

### flux-drive-spec 1.0 Core

Implements:
- 3-phase lifecycle (triage → launch → synthesize)
- Agent scoring with `base_score` (0-3) and `project_bonus` (0-1): minimum viable scoring (0-4 range)
- Dynamic slot ceiling (minimum 4, maximum 12)
- Two-stage dispatch with expansion decision
- Findings Index output format
- Completion signaling protocol
- Deduplication and verdict computation

Core implementations MAY skip `domain_boost` and `domain_agent_bonus` (both require domain detection). The full scoring formula in [core/scoring.md](core/scoring.md) documents all components; Core conformance requires only `base_score` + `project_bonus`.

### flux-drive-spec 1.0 Core + Domains

Additionally implements:
- Weighted signal scoring for domain detection
- Multi-domain classification
- `domain_boost` (0-2) and `domain_agent_bonus` (0-1) scoring components: extends scoring range to 0-7
- Domain-specific criteria injection

### flux-drive-spec 1.0 Core + Knowledge

Additionally implements:
- Knowledge entry format with provenance tracking
- Independent vs. primed confirmation distinction
- Temporal decay (configurable review count)
- Knowledge retrieval and injection into agent prompts

## Versioning

This spec uses [Semantic Versioning](https://semver.org/):

- **Major** (2.0, 3.0): Breaking changes to core protocol or contracts
- **Minor** (1.1, 1.2): New extensions, non-breaking additions to core
- **Patch** (1.0.1, 1.0.2): Clarifications, typo fixes, example additions

The spec version is independent of interflux's version. An implementation conforming to "flux-drive-spec 1.0" works with any interflux version that also conforms to 1.0.

## Reading order

For newcomers, we recommend:

1. **This README**: understand what flux-drive is and the conformance levels
2. **[core/protocol.md](core/protocol.md)**: the 3-phase lifecycle (the big picture)
3. **[contracts/findings-index.md](contracts/findings-index.md)**: the output format (the interface)
4. **[contracts/completion-signal.md](contracts/completion-signal.md)**: how agents signal done
5. **[contracts/synthesis-delegation.md](contracts/synthesis-delegation.md)**: how the host delegates synthesis (and degrades without it)
6. **[core/scoring.md](core/scoring.md)**: how agents are selected
7. **[core/staging.md](core/staging.md)**: how dispatch adapts to findings
8. **[core/synthesis.md](core/synthesis.md)**: how results are aggregated
9. **[extensions/domain-detection.md](extensions/domain-detection.md)**: optional domain awareness
10. **[extensions/knowledge-lifecycle.md](extensions/knowledge-lifecycle.md)**: optional review memory

## Directory structure

```
docs/spec/
├── README.md                            # This file
├── core/
│   ├── protocol.md                      # 3-phase lifecycle
│   ├── scoring.md                       # Agent selection algorithm
│   ├── staging.md                       # Stage expansion logic
│   └── synthesis.md                     # Findings aggregation
├── extensions/
│   ├── domain-detection.md              # Domain signal scoring
│   ├── knowledge-lifecycle.md           # Knowledge decay + accumulation
│   ├── reaction-round.md               # Phase 2.5 inter-agent critique
│   ├── budget-system.md                # Token budget enforcement
│   ├── cross-model-dispatch.md         # Model tier routing
│   └── agent-dropout.md               # Redundancy filtering
└── contracts/
    ├── findings-index.md                # Agent output format
    ├── completion-signal.md             # Completion signaling
    ├── synthesis-delegation.md          # Host -> synthesizer delegation + fallback
    ├── pollard-0.1.md                   # Claim-to-outcome contract v0.1
    ├── pollard-0.2.md                   # Brief-first claim-to-outcome contract v0.2
    └── pollard-skaffen-feedback-0.1.md  # Skaffen -> Alephspect -> Pollard read-only feedback
```
