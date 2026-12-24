---
name: aleph-flux
description: Unified multi-agent review/research orchestrator (drive, review, melange modes); supersedes flux-engine, flux-review-engine, flux-melange-engine.
---

# Aleph Flux (Compact)

Multi-agent review & research across three modes:
- **`drive`** (default: `/pollard:flux-drive`, `/pollard:flux-research`): scored triage → parallel launch → Stage 2 expansion (when Stage 2 candidates exist) + default reaction round → synthesis.
- **`review`** (`/pollard:flux-review`): 2–4 semantic-distance tracks (adjacent → esoteric) with model-family-weighted convergence.
- **`melange`** (`/pollard:flux-melange`): closed-loop heat-ledger rounds (`DEEPEN`/`FUSE`/`STEER-WIDE`/`PROBE-DISAGREEMENT`), Novelty/Risk/Taste scoring.

## Hard Invariants

1. **Reasoning contract:** Under Clavain, call `ic --json route dispatch --role=plan-review --producer-identity=<author>` for consequential plans; keep model/effort/policy-hash receipts and reviewer independence.
2. **Output isolation:** Resolve absolute `OUTPUT_DIR` and acquire `.run-{UUID}.lock` (auto-suffix on contention) before cleaning stale `.md` files.
3. **Melange safety:** Write all `docs/research/flux-melange/` artifacts via `Write`/`Edit` only (triggers `PreToolUse` redaction guard); dispatch workers as `pollard:melange-worker`.
4. **Lazy phase loads:** Read phase contracts on demand from `../flux-engine/phases/`, `../flux-review-engine/phases/`, or `../flux-melange-engine/phases/`.

Supersedes `flux-engine`, `flux-review-engine`, and `flux-melange-engine`.
