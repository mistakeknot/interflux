---
name: pollard
description: Brief-first Pollard workflow entry point across research, explore, review, dialectic, and evaluate — scaffolds a 1-page brief plus validated pollard/0.2 appendix and closes the loop with receipt-locked revisions
user_invocable: true
argument-hint: "[research|explore|review|dialectic|evaluate|decision|adoption|outcome] <question, target, or record path>"
---

# /interflux:pollard

Unified brief-first entry point for Pollard workflows in `interflux`.

## Arguments

<pollard_request> #$ARGUMENTS </pollard_request>

## Execution

Load the `interflux:pollard-brief` (`skills/pollard-brief/SKILL.md`) skill and follow its simple-default escalation ladder:

1. **Default (1 investigator, brief-first):** Determine the mode (`research`, `explore`, `review`, `dialectic`, or `evaluate`; default `research` if unspecified), scaffold `brief.md` + compact `pollard/0.2` JSON (`record.json`, ~40–80 lines) using `scripts/pollard_record.py init` with at least one pinned external source (`--git-source` / `--source-git` or `--source-file`, appending `#Lstart-Lend` for `direct_observation`), and validate automatically with `scripts/pollard_validate.py --git-root` (or `--sources-root` / `--brief-root`). Never hand-author raw JSON from scratch.
2. **Escalate within budget only on genuine contradiction, uncertainty, or high stakes:**
   - Cross-AI second opinion: `/interflux:interpeer` (`interflux:interpeer-engine`)
   - Structured thesis/antithesis: `/interflux:dialectic`
   - **Multi-agent council remains parked** until it beats the single-investigator baseline on the 4-case Graduation Bar (`>= 4` unseen cases, independent readers, median review time `<= +10%`, no higher spend).
3. **Independent cross-lab reader (consequential records):** Route the brief and appendix to one independent cross-lab reader to audit `limits[]`, `experiment.falsifier`, `next_checks[]`, and pinned `@L...` line citations.
4. **Close the loop with receipt-locked revisions:** When the request is `decision`, `adoption`, or `outcome` (or closing an existing record), run `scripts/pollard_record.py record-decision`, `record-adoption`, or `record-outcome` (or `revise`) so `scripts/pollard_validate.py --previous` verifies every transition atomically while keeping `adoption` and `outcome` at `"UNKNOWN"` until verified `Citadel`/Beads/`Autarch` receipts exist.

## Quick Examples

```bash
# Start a brief-first investigation pinned to a local git checkout
/interflux:pollard research "Should service X adopt SQLite WAL mode?"

# Close the loop on an existing pollard/0.2 record via offline CLI helper
python3 scripts/pollard_record.py record-decision ./case/record.json --out ./case/record.v2.json --receipt-id DEC-1 --status approved --authority tech-lead
python3 scripts/pollard_record.py record-adoption ./case/record.v2.json --out ./case/record.v3.json --status adopted --receipt-id PR-99 --evidence-ref "pr:99@deadbeef"
python3 scripts/pollard_record.py record-outcome ./case/record.v3.json --out ./case/record.v4.json --status helped --receipt-id EVAL-1 --evidence-ref "alephspect:summary-w51"
```
