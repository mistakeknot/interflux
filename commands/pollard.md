---
name: pollard
description: "Use before a costly or hard-to-undo choice, to think through the options with evidence and one outside reader, or afterwards to record what was decided and what came of it."
user_invocable: true
argument-hint: "[receipt|adoption|outcome|decision|research|explore|review|dialectic|evaluate] <question, target, or record path>"
---

# /pollard:pollard

Entry point for the two-stage `5C` Pollard workflow in `pollard` (post-decision receipt & `adoption -> outcome` tracker).

## Arguments

<pollard_request> #$ARGUMENTS </pollard_request>

## Execution

Load the `pollard:pollard-brief` (`skills/pollard-brief/SKILL.md`) skill and follow the two-stage `5C` posture:

0. **Look Back First (Before Stage 1):** Spend a few minutes checking whether the owner already decided this (decision log, tracker, approvals, saved records, earlier threads — cite and stop unless new evidence or owner reopens) and whether an existing feature is really used (callers, logs, recent output — say where you looked; if none found, ask whether to keep it before spending more). State both answers in 1–2 lines; skip only when recording an already made decision, adoption, or outcome.
1. **Stage 1 — Pre-Decision Deliberation (Interactive Tradeoffs + Cross-Lab Audit):** Do **not** spend tokens authoring heavy upfront pre-decision `pollard/0.2` memos. Walk assumptions and tradeoffs interactively with the decision owner and audit consequential calls with **one independent cross-lab reader** (`limits[]`, `experiment.falsifier`, unchecked facts, pinned `@L...` citations). Escalate within budget only on genuine contradiction or high stakes to `/pollard:interpeer` (`pollard:pollard-peer`, `peer` mode) or `/pollard:dialectic` (`pollard:pollard-peer`, `dialectic` mode); **multi-agent council remains PARKED** behind the 4-case **Graduation Bar** (`>= 4` unseen cases, independent readers, median review time `<= +10%`, no higher spend).
   - **Choosing the reader:** When Claude did the work, prefer a Gemini reader reading the material fresh and not told to argue against it. For other authors, use any other model family. If Gemini is unavailable, use another family and say so; never use the author's own family. This is advice, not a replacement for a review that a project requires.
2. **Stage 2 — Post-Decision Receipt Capture (1-Step Primary `/pollard:pollard` Workflow):** Once a decision is ratified, capture `brief.md` + compact `pollard/0.2` `record.json` (~40–80 lines) in one command using `scripts/pollard_record.py init --decision-status ... --decision-receipt-id ... --decision-authority ...` (or `--decided-by ...`) with at least one pinned external source (`--git-source` / `--source-git` or `--source-file`, appending `#Lstart-Lend` for `direct_observation`) and automatic fail-closed validation via `scripts/pollard_validate.py`. Never hand-author raw JSON from scratch. (Omit `--decision-*` flags on `init` only when an explicit pre-decision `decision: null` draft is wanted.)
3. **Track `adoption -> outcome` Through Observation Windows:** Keep `adoption` and `outcome` at `"UNKNOWN"` until verified `Citadel`/Beads/`Autarch` receipts exist and observation windows close. Close the loop atomically with `scripts/pollard_record.py record-adoption` once shipped and `record-outcome` paired with verified `Alephspect` feedback (`scripts/pollard_outcome_collect.py` / `docs/spec/contracts/pollard-skaffen-feedback-0.1.md`), using `record-decision` / `revise` whenever updating pre-decision records or superseding receipts.

## Quick Examples

```bash
# 1-step post-decision receipt capture pinned to a local git checkout (adoption/outcome stay "UNKNOWN")
python3 scripts/pollard_record.py init \
  --out-dir ./case \
  --id POLL-WAL-1 \
  --owner platform-lead \
  --question "Should service X adopt SQLite WAL mode?" \
  --decision-status approved \
  --decision-receipt-id DEC-1 \
  --decision-authority tech-lead \
  --git-root /path/to/repos \
  --git-source "svc:src/db.py#L10-L25"

# Track verified adoption and post-window outcome receipts atomically
python3 scripts/pollard_record.py record-adoption ./case/record.json --out ./case/record.v2.json --status adopted --receipt-id PR-99 --evidence-ref "pr:99@deadbeef" --brief-root ./case --git-root /path/to/repos
python3 scripts/pollard_record.py record-outcome ./case/record.v2.json --out ./case/record.v3.json --status helped --receipt-id EVAL-1 --evidence-ref "alephspect:summary-w51" --brief-root ./case --git-root /path/to/repos
```
