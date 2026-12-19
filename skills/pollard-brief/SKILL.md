---
name: pollard-brief
description: Unified brief-first Pollard workflow across research, explore, review, council/dialectic, and evaluate — defaults to 1 investigator writing a 1-page brief plus compact validated pollard/0.2 appendix, escalating only on genuine contradiction or high stakes, routing consequential records to one independent cross-lab reader, and closing the loop with receipt-locked revisions.
user_invocable: true
argument-hint: "<mode: research|explore|review|dialectic|evaluate> <question or target>"
---

# /interflux:pollard-brief

Unified, brief-first workflow for all five Pollard modes (**research**, **explore**, **review**, **council/dialectic**, **evaluate**) built on the `pollard/0.2` companion contract (`docs/spec/contracts/pollard-0.2.md`).

> **Authority boundary:** Pollard is strictly read-only with respect to host verdicts and gates. It scaffolds and validates evidence-backed briefs and tracks distinct reviewers vs. distinct evidence origins without numeric consensus scores. `interflux`, `intersynth`, `Clavain`, and `Citadel` retain decision and gate authority; `Alephspect` owns learning loops; `Alephrank` owns routing.

## Unified Simple-Default Escalation Ladder

Every Pollard workflow starts at **Tier 1** and escalates only when the trigger condition is met:

| Tier | Default / Trigger | Mechanism | Hard Guardrails |
|---|---|---|---|
| **1. Default** | All 5 workflows start here | **1 investigator** writes a 1-page `brief.md` + compact `pollard/0.2` JSON appendix (`~40–80` lines) via `scripts/pollard_record.py init`, validated automatically via `scripts/pollard_validate.py --git-root` | Never hand-edit raw `pollard/0.2` JSON from scratch; one atomic fact per claim; mandatory `limits[]` + `experiment.falsifier`; `adoption`/`outcome` stay `"UNKNOWN"` |
| **2. Escalate** | Genuine contradiction, unresolved uncertainty, or high stakes (within budget) | `/interflux:interpeer` (cross-AI second opinion via `interflux:interpeer-engine`) or `/interflux:dialectic` (structured thesis/antithesis) | Multi-agent council stays **PARKED** until the **4-case Graduation Bar** passes (`>= 4` unseen cases with independent readers, median review time `<= +10%`, no higher spend); no unapproved paid API spend |
| **3. Cross-Lab Check** | Consequential decisions, migrations, policy/architecture changes | Route the brief + appendix to **one independent cross-lab reader** (separate model family / producer identity) | Reader verifies `limits[]`, concrete `experiment.falsifier`, `next_checks[]`, and pinned line citations (`@L...`) against source files or commits |
| **4. Close the Loop** | Decision made, change shipped, or post-adoption evidence observed | `scripts/pollard_record.py record-decision`, `record-adoption`, `record-outcome` (or `revise`) | Every revision is fail-closed validated with `scripts/pollard_validate.py --previous <old> <new>` before atomic write; links `Citadel` / Beads / `Autarch` `insight_ref` receipts; `adoption`/`outcome` stay `"UNKNOWN"` until verified receipts exist |

## Mapping the Five Pollard Workflows

| Workflow | Entry Surface | Brief-First Protocol | Escalation Target (Only When Triggered) |
|---|---|---|---|
| **Research** | `/interflux:pollard research ...` / `/interflux:flux-research` / `/interflux:research` | Single investigator frames the question, pins primary files/commits, writes 1-page `brief.md` + `record.json` | `/interflux:deep-research` for multi-source extraction; `/interflux:interpeer` on conflicting sources |
| **Explore** | `/interflux:pollard explore ...` / `/interflux:flux-explore` | Capture framing, candidate options, and kill criteria in `brief.md` + `experiment.falsifier` before fanning out | `/interflux:flux-explore` across adjacent/orthogonal domains when default framing is stuck |
| **Review** | `/interflux:pollard review ...` / `/interflux:flux-drive` / `/interflux:flux-review` | Distill contested findings into atomic claims with `@L...` pointers, repo-level `origin_id`, `limits[]`, and optional check-backed `counter[]` | `/interflux:interpeer` on P0/P1 findings or reviewer disagreement |
| **Council / Dialectic** | `/interflux:pollard dialectic ...` / `/interflux:dialectic` / `/interflux:interpeer` | Record unmerged `positions[]` (never `consensus` or `weighted_score`) with concrete settling `check` fields | `/interflux:dialectic` for structured thesis/antithesis; **multi-agent council remains PARKED** pending the 4-case Graduation Bar |
| **Evaluate** | `/interflux:pollard evaluate ...` / `FluxBench` | Test `experiment.falsifier` against verified adoption/outcome receipts and read-only `Alephspect` summaries (`docs/spec/contracts/pollard-skaffen-feedback-0.1.md`) | Escalate to `inconclusive` / reject calibration when `coverage_rate < 0.80`, `missing_data_rate > 0.20`, or `cohort_size < 10` |

## Step-by-Step Procedure

### Step 1: Scaffold Brief + Compact `pollard/0.2` Appendix (Never Hand-Author Raw JSON)

Locate `scripts/pollard_record.py` and `scripts/pollard_validate.py` under `${CLAUDE_PLUGIN_ROOT}/scripts` (or the local `interflux` checkout), then scaffold with real UTC `as_of` and at least one pinned external source (`--git-source` / `--source-git` or `--source-file`; `brief.md` is never self-cited so editing the brief never breaks `sha256` verification):

```bash
# Pinning a local git repository checkout with explicit verified line range #Lstart-Lend
python3 scripts/pollard_record.py init \
  --out-dir ./pollard-case \
  --id POLL-EXAMPLE-1 \
  --owner architecture-lead \
  --visibility internal \
  --insight-ref BEAD-123 \
  --question "Should module X switch to lazy loading by default?" \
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

- **Explicit line ranges (`#Lstart-Lend` or `#Lstart`) for verified provenance:** Append `#L<start>-L<end>` or `#L<start>` to `--source-file` (`rel/path.md#L10-L20`) or `--git-source` / `--source-git` (`alias:path@commit#L10-L20` or `alias:path#L10-L20`). `pollard_record.py init` verifies `1 <= start <= end <= actual_line_count` against the pinned file or git blob and records `evidence_kind: "direct_observation"` with that exact range.
- **When `#Lstart-Lend` is omitted:** `pollard_record.py init` never fabricates `@L1-L5` as `direct_observation`. Instead it cites `@L1` with `evidence_kind: "unverified"` and emits a structured warning advising an explicit `#Lstart-Lend` range (passing `--evidence-kind direct_observation` without `#Lstart-Lend` fails closed).
- For private or mutable documents without a public git commit, pass `--sources-root DIR --source-file "rel/path.md#L1-L15"` instead of `--git-root` / `--git-source`.

`pollard_record.py init` stages and runs `scripts/pollard_validate.py` fail-closed before creating output directories or atomically writing `brief.md` and `record.json` (~50–70 lines, using mode `0600` when `--visibility private`). Edit `brief.md` freely to keep the human narrative to one scannable page, and keep `record.json` limited to decision-bearing claims.

### Step 2: Validate Directly Against Disk / Git Commits

After updating `brief.md` or adding pinned sources, re-validate offline:

```bash
python3 scripts/pollard_validate.py ./pollard-case/record.json \
  --brief-root ./pollard-case \
  --git-root /path/to/repos \
  --json
```

Confirm `"ok": true`, `"sources_verified": true`, `"brief_verified": true`, and review `accounting.distinct_reviewers` vs. `accounting.distinct_evidence_origins` (never collapse them into one score).

### Step 3: Escalate Only on Trigger & Route Consequential Briefs to One Cross-Lab Reader

- If findings are straightforward and low-risk, stop at Tier 1 and hand the brief to the decision owner.
- If there is a **genuine contradiction, unresolved uncertainty, or high-stakes tradeoff**, escalate within budget to:
  - `/interflux:interpeer` for a quick cross-AI second opinion, or
  - `/interflux:dialectic` for structured thesis/antithesis with explicit falsifiers.
  - Do **not** launch a multi-agent council arm unless an explicit graduation experiment is authorized against the 4-case Graduation Bar.
- For **consequential records**, route `brief.md` + `record.json` to **one independent cross-lab reader** with three explicit checks:
  1. Are `limits[]` and `next_checks[]` honest about cheap unchecked host/runtime facts?
  2. Is `experiment.falsifier` concrete enough to trigger a revert or re-evaluation?
  3. Do all pinned `@L...` citations support each atomic claim without bundling multiple facts?

### Step 4: Close the Loop With Receipt-Locked Revisions

Never mutate `decision`, `adoption`, or `outcome` by hand. Use `pollard_record.py` so every revision advances `as_of`, preserves immutable claim statements and append-only `status_changes[]`, links external `Citadel` / Beads / `Autarch` `insight_ref` receipts, and passes `pollard_validate.py --previous <old> <new>` fail-closed before atomic swap:

```bash
# 1. Record host/human decision (adoption and outcome remain "UNKNOWN")
python3 scripts/pollard_record.py record-decision ./pollard-case/record.json \
  --out ./pollard-case/record.v2.json \
  --receipt-id DEC-BEAD-123 \
  --status approved \
  --authority engineering-lead \
  --insight-ref BEAD-123 \
  --brief-root ./pollard-case \
  --git-root /path/to/repos

# 2. Record verified adoption receipt once merged/deployed (outcome remains "UNKNOWN")
python3 scripts/pollard_record.py record-adoption ./pollard-case/record.v2.json \
  --out ./pollard-case/record.v3.json \
  --status adopted \
  --receipt-id PR-42-MERGED \
  --evidence-ref "pr:42@abcdef123456" \
  --brief-root ./pollard-case \
  --git-root /path/to/repos

# 3. Record verified post-adoption outcome receipt against experiment.falsifier
python3 scripts/pollard_record.py record-outcome ./pollard-case/record.v3.json \
  --out ./pollard-case/record.v4.json \
  --status helped \
  --receipt-id EVAL-2026-12 \
  --evidence-ref "alephspect:summary-2026w51" \
  --brief-root ./pollard-case \
  --git-root /path/to/repos
```

Use `scripts/pollard_record.py revise` (with `--in-place` or `--out`, `--force` to overwrite an existing regular `--out` file, `--supersede` to replace an existing receipt, `--allow-without-decision` for historical adoptions without a prior decision receipt, `--status-change`, `--remove-settled`, or `--upgrade-to-0-2` with `--objection-check ID:TEXT` for open `pollard/0.1` objections) when combining objection status transitions or upgrading a `pollard/0.1` record to `pollard/0.2`.

## Hard Invariants

1. **Brief primary, JSON compact:** `brief.md` stays <= 1 page; `record.json` stays a compact `~40–80` line appendix of contested, decision-bearing claims.
2. **Never hand-author raw JSON from scratch:** Always scaffold with `scripts/pollard_record.py init` and transition receipts with `record-decision` / `record-adoption` / `record-outcome` / `revise`.
3. **Receipt-locked states:** `adoption` and `outcome` MUST remain `"UNKNOWN"` until verified receipts exist; `outcome` cannot leave `"UNKNOWN"` while `adoption` is `"UNKNOWN"`.
4. **Separate accounting, zero consensus scores:** Track `distinct_reviewers` and `distinct_evidence_origins` separately; never emit `consensus`, `merged`, `weighted_score`, or `numeric_score`.
5. **Council parked:** Multi-agent council stays parked until it beats the single-investigator baseline on `>= 4` unseen cases with independent readers, median review time within `+10%`, and no higher spend.
6. **Public hygiene:** Synthetic fixtures only in repository examples and tests; zero local user home paths, private hostnames, or personal emails.
