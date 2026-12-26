# Pollard Brief — CLI Procedures & Detailed Protocol Reference

Detailed CLI examples, flag validation rules, and revision commands moved from `SKILL.md` so the top-level skill stays concise while losing no content.

## Empirical `eval-v2` Rationale for the Two-Stage `5C` Posture

Empirical `eval-v2` midpoint evidence showed that heavy upfront pre-decision `pollard/0.2` memo authoring cost `1.52x–2.34x` author input tokens and `+40%–61%` wall-clock versus 1-page prose, offline schema/git validation alone still missed semantic false certainties that blind cross-lab review caught across both arms, and big-bang 1-page memo approval stalled compared to interactive assumption-by-assumption tradeoff review (`~1.5–3m`/part).

## Step-by-Step Procedure

### Step 1: Capture Post-Decision Receipt in 1 Step (Never Hand-Author Raw JSON)

Locate `scripts/pollard_record.py` and `scripts/pollard_validate.py` under `${CLAUDE_PLUGIN_ROOT}/scripts` (or the local `pollard` checkout). After Stage 1 interactive tradeoff deliberation is ratified, capture `brief.md` + compact `pollard/0.2` `record.json` (~50–75 lines) in one command with real UTC `as_of`, the ratified decision flags, and at least one pinned external source (`--git-source` / `--source-git` or `--source-file`; `brief.md` is never self-cited so editing prose never breaks `sha256` verification):

```bash
# 1-step post-decision receipt capture (adoption & outcome stay "UNKNOWN")
python3 scripts/pollard_record.py init \
  --out-dir ./pollard-case \
  --id POLL-EXAMPLE-1 \
  --owner architecture-lead \
  --visibility internal \
  --insight-ref BEAD-123 \
  --question "Should module X switch to lazy loading by default?" \
  --decision-status approved \
  --decision-receipt-id DEC-BEAD-123 \
  --decision-authority engineering-lead \
  --decided-by architecture-lead \
  --decision-evidence-ref "citadel:DEC-BEAD-123" \
  --git-root /path/to/repos \
  --git-source "my-repo:src/loader.py#L10-L25" \
  --claim "Default startup loads loader.py eagerly on every session." \
  --limit "Verified on static source; live startup latency remains unchecked in CHK-1." \
  --prediction "Lazy loading removes startup parse overhead without breaking callers." \
  --falsifier "Revert if cold-start tests fail or p95 dispatch latency rises > 10%." \
  --next-check "Benchmark cold-start latency on staging harness." \
  --next-check-owner ops-steward \
  --next-check-cost "~2m local run"
```

- **1-step decision receipt validation:** Passing any of `--decision-status`, `--decided-by`, `--decision-receipt-id`, `--decided-at`, `--decision-authority`, or `--decision-evidence-ref` requires complete valid decision fields (`status`, `receipt_id`, and `authority` via `--decision-authority` or `--decided-by`), enforces `decided_at <= as_of`, validates fail-closed via `scripts/pollard_validate.py`, and renders the ratified decision in `brief.md` (escaping raw HTML `<` in prose).
- **Pre-decision `decision: null` compatibility:** Omit all `--decision-*` / `--decided-*` flags on `init` to scaffold a pre-decision `decision: null` record when explicitly wanted.
- **Explicit line ranges (`#Lstart-Lend` or `#Lstart`) for verified provenance:** Append `#L<start>-L<end>` or `#L<start>` to `--source-file` (`rel/path.md#L10-L20`) or `--git-source` / `--source-git` (`alias:path@commit#L10-L20` or `alias:path#L10-L20`). `pollard_record.py init` verifies `1 <= start <= end <= actual_line_count` and records `evidence_kind: "direct_observation"`.
- **When `#Lstart-Lend` is omitted:** `pollard_record.py init` never fabricates `@L1-L5` as `direct_observation`; it cites `@L1` with `evidence_kind: "unverified"` and emits a structured warning (passing `--evidence-kind direct_observation` without `#Lstart-Lend` fails closed).
- For private or mutable documents without a public git commit, pass `--sources-root DIR --source-file "rel/path.md#L1-L15"` instead of `--git-root` / `--git-source` (mode `0600` is enforced when `--visibility private`).
- **Set `experiment.check_by` when recording a decision:** Pass `--check-by YYYY-MM-DD` on `init`, `record-decision`, or `revise` so the outcome check date is stored in `experiment.check_by` and preserved through later `record-adoption` and `record-outcome` revisions.

### Step 2: Validate Offline Against Disk / Git Commits

Re-validate offline after editing `brief.md` or updating receipts:

```bash
python3 scripts/pollard_validate.py ./pollard-case/record.json \
  --brief-root ./pollard-case \
  --git-root /path/to/repos \
  --json
```

Confirm `"ok": true`, `"sources_verified": true`, `"brief_verified": true`, zero unexpected warnings (including `decision_after_adoption` temporal inversions), and review `accounting.distinct_reviewers` vs. `accounting.distinct_evidence_origins` separately.

### Step 3: Independent Cross-Lab Audit & Escalation

- During Stage 1 pre-decision deliberation (and on consequential post-decision records), route the tradeoff assumptions or brief + appendix to **one independent cross-lab reader** (separate model family / producer identity) checking:
  1. Are `limits[]` and `next_checks[]` honest about cheap unchecked host/runtime facts?
  2. Is `experiment.falsifier` concrete enough to trigger a revert or re-evaluation?
  3. Do all pinned `@L...` citations support each atomic claim without bundling multiple facts or false certainties?
- **Choosing the reader:** When Claude did the work, prefer a Gemini reader reading the material fresh and not told to argue against it. For other authors, use any other model family. If Gemini is unavailable, use another family and say so; never use the author's own family. This is advice, not a replacement for a review that a project requires.
- Escalate within budget only on **genuine contradiction, unresolved uncertainty, or high stakes** to `/pollard:interpeer` or `/pollard:dialectic`. Do **not** launch a multi-agent council arm unless an explicit graduation experiment is authorized against the 4-case **Graduation Bar**.

### Step 4: Close the Loop (`adoption -> outcome`) With Receipt-Locked Revisions

Never mutate `decision`, `adoption`, or `outcome` by hand. Use `scripts/pollard_record.py` so every revision advances `as_of`, preserves immutable claim statements and append-only `status_changes[]`, links `Citadel` / Beads / `Autarch` `insight_ref` receipts, and passes `scripts/pollard_validate.py --previous <old> <new>` fail-closed before atomic write:

```bash
# (Only if initialized pre-decision with decision: null) Record host/human decision
python3 scripts/pollard_record.py record-decision ./pollard-case/record.json \
  --out ./pollard-case/record.v2.json \
  --receipt-id DEC-BEAD-123 \
  --status approved \
  --authority engineering-lead \
  --insight-ref BEAD-123 \
  --brief-root ./pollard-case \
  --git-root /path/to/repos

# 1. Record verified adoption receipt once merged/deployed (outcome remains "UNKNOWN")
python3 scripts/pollard_record.py record-adoption ./pollard-case/record.json \
  --out ./pollard-case/record.v2.json \
  --status adopted \
  --receipt-id PR-42-MERGED \
  --evidence-ref "pr:42@abcdef123456" \
  --brief-root ./pollard-case \
  --git-root /path/to/repos

# 2. Once the observation window closes, collect/verify Alephspect feedback
#    (scripts/pollard_outcome_collect.py / docs/spec/contracts/pollard-skaffen-feedback-0.1.md)
#    and record the verified post-adoption outcome receipt against experiment.falsifier
python3 scripts/pollard_record.py record-outcome ./pollard-case/record.v2.json \
  --out ./pollard-case/record.v3.json \
  --status helped \
  --receipt-id EVAL-2026-12 \
  --evidence-ref "alephspect:summary-2026w51" \
  --brief-root ./pollard-case \
  --git-root /path/to/repos
```

Use `scripts/pollard_record.py revise` (with `--in-place` or `--out`, `--force` to overwrite an existing regular `--out` file, `--supersede` to replace an existing receipt, `--allow-redecision-after-adoption` for explicit post-adoption re-decisions, `--allow-without-decision` for historical adoptions without a prior decision receipt, `--status-change`, `--remove-settled`, or `--upgrade-to-0-2` with `--objection-check ID:TEXT` for open `pollard/0.1` objections) when combining transitions or upgrading `pollard/0.1` records.

Run `scripts/pollard_record.py due` weekly to surface decided records whose `outcome` is still `"UNKNOWN"` and whose `experiment.check_by` is on or before the target date (plus decided records missing `check_by`):

```bash
python3 scripts/pollard_record.py due ./pollard-cases [--as-of YYYY-MM-DD] [--json]
```
