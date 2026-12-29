---
name: pollard-brief
description: "Use before a costly or hard-to-undo choice (architecture, data model, naming, vendor, direction) to weigh the options and trade-offs, and afterwards to record the decision and check later whether it worked."
user_invocable: true
argument-hint: "<mode: receipt|adoption|outcome|research|explore|review|dialectic|evaluate> <question, target, or record path>"
---

# /pollard:pollard-brief

Two-stage `5C` workflow for all five Pollard modes (**research**, **explore**, **review**, **council/dialectic**, **evaluate**) built on the `pollard/0.2` companion contract (`docs/spec/contracts/pollard-0.2.md`).

> **Authority boundary:** Pollard is strictly read-only with respect to host verdicts and gates. It captures validated post-decision receipts, pins primary sources, and tracks distinct reviewers vs. distinct evidence origins without numeric consensus scores. `pollard`, `intersynth`, `Clavain`, and `Citadel` retain decision and gate authority; `Alephspect` owns learning loops; `Alephrank` owns routing.

## Before Stage 1: Look Back First

Spend a few minutes checking two questions before Stage 1 (skip only when recording an already made decision, or an adoption or outcome):
- **Has this already been decided?** Search the decision owner's earlier decisions (decision log, tracker, approvals, saved decision records, earlier threads). If yes, say so with the source and stop, unless there is new evidence or the owner asks to reopen it.
- **Is the thing really used?** Before improving, extending, or testing an existing feature, look for real use (callers, logs, recent output). If you find none, say so and ask whether to keep it before spending more; "not found" is not "not used", so say where you looked.
- State both answers in one or two lines. This takes minutes; it is not a research project.

## Two-Stage `5C` Posture (Primary Workflow)

| Stage | Purpose | Mechanism | Hard Guardrails |
|---|---|---|---|
| **Stage 1: Pre-Decision Deliberation** | Reach a sound call quickly without heavy upfront JSON authoring | **Interactive assumption-by-assumption tradeoff review** audited by **one independent cross-lab reader** (separate model family / producer identity); escalate only on genuine contradiction or high stakes to `/pollard:interpeer` or `/pollard:dialectic` (`pollard:pollard-peer`) | Avoid heavy upfront pre-decision `pollard/0.2` memos; **multi-agent council remains PARKED** behind the 4-case **Graduation Bar** (`>= 4` unseen cases with independent readers, median review time `<= +10%`, no higher spend); no unapproved paid API spend |
| **Stage 2: Post-Decision Receipt & `adoption -> outcome` Tracker (`/pollard:pollard`)** | Record the ratified call once decided, then verify real-world execution and outcomes | Fast **1-step post-decision capture** via `scripts/pollard_record.py init --decision-status ...`, followed by `record-adoption` and `record-outcome` (`scripts/pollard_outcome_collect.py` / `docs/spec/contracts/pollard-skaffen-feedback-0.1.md`) | Never hand-author raw `pollard/0.2` JSON from scratch; one atomic fact per claim; mandatory `limits[]` + `experiment.falsifier`; keep `adoption` and `outcome` at `"UNKNOWN"` until verified receipts exist and observation windows close; validate every write fail-closed with `scripts/pollard_validate.py` |

*Backward compatibility:* Omit `--decision-*` flags on `scripts/pollard_record.py init` when an explicit pre-decision `decision: null` draft is wanted, then close it later with `scripts/pollard_record.py record-decision`.

## Mapping the Five Pollard Workflows

| Workflow | Entry Surface | Stage 1 (Pre-Decision) & Stage 2 (Post-Decision) Protocol | Escalation Target (Only When Triggered) |
|---|---|---|---|
| **Research** | `/pollard:pollard research ...` / `/pollard:flux-research` / `/pollard:research` | Resolve key assumptions interactively with pinned primary files/commits and cross-lab audit; capture ratified call in 1 step via `pollard_record.py init --decision-status ...` | `pollard:pollard-research` (`/pollard:research`) for multi-source extraction; `/pollard:interpeer` (`pollard:pollard-peer`) on conflicting sources |
| **Explore** | `/pollard:pollard explore ...` / `/pollard:flux-explore` | Compare candidate options and kill criteria interactively before fanning out; record the chosen path + `experiment.falsifier` once decided | `/pollard:flux-explore` across adjacent/orthogonal domains when framing is stuck |
| **Review** | `/pollard:pollard review ...` / `/pollard:flux-drive` / `/pollard:flux-review` | Audit contested findings with one independent cross-lab reader (`@L...` pointers, repo-level `origin_id`, `limits[]`, optional check-backed `counter[]`); log ratified disposition in `record.json` | `/pollard:interpeer` (`pollard:pollard-peer`) on P0/P1 findings or reviewer disagreement |
| **Council / Dialectic** | `/pollard:pollard dialectic ...` / `/pollard:dialectic` / `/pollard:interpeer` | Record unmerged `positions[]` (never `consensus` or `weighted_score`) with concrete settling `check` fields; capture the ratified resolution post-decision | `/pollard:dialectic` (`pollard:pollard-peer`, `dialectic` mode) for structured thesis/antithesis; **multi-agent council remains PARKED** pending the 4-case Graduation Bar |
| **Evaluate** | `/pollard:pollard evaluate ...` / `FluxBench` | Test `experiment.falsifier` against verified adoption and post-adoption outcome receipts via `scripts/pollard_outcome_collect.py` and read-only `Alephspect` summaries (`docs/spec/contracts/pollard-skaffen-feedback-0.1.md`) | Record `inconclusive` (or keep `"UNKNOWN"`) and refuse calibration when `coverage_rate < 0.80`, `missing_data_rate > 0.20`, or `cohort_size < 10` |

## Step-by-Step Procedure (Summary)

**Read [references/cli-procedures.md](references/cli-procedures.md) before running CLI commands** — it contains the full command examples, flag rules, and `eval-v2` rationale.

1. **Capture post-decision receipt in 1 step:** Run `scripts/pollard_record.py init` with `--decision-status`, `--decision-receipt-id`, `--decision-authority` (or `--decided-by`), `--decision-evidence-ref`, and pinned sources (`#Lstart-Lend` for `direct_observation`; omitted ranges stay `unverified`). Omit `--decision-*` flags only for explicit pre-decision `decision: null` drafts.
2. **Validate offline:** Run `scripts/pollard_validate.py <record.json> --brief-root <dir> --git-root <repos> --json` and confirm `"ok": true`, `"sources_verified": true`, `"brief_verified": true`, and zero `decision_after_adoption` inversions.
3. **Independent cross-lab audit & escalation:** Audit `limits[]`, `experiment.falsifier`, and `@L...` citations with one independent cross-lab reader; escalate only on genuine contradiction or high stakes to `/pollard:interpeer` or `/pollard:dialectic` (never launch multi-agent council without Graduation Bar authorization).
   - **Choosing the reader:** When Claude did the work, prefer a Gemini reader reading the material fresh and not told to argue against it. For other authors, use any other model family. If Gemini is unavailable, use another family and say so; never use the author's own family. This is advice, not a replacement for a review that a project requires.
4. **Close the loop (`adoption -> outcome`):** Transition receipts atomically via `record-decision`, `record-adoption`, `record-outcome`, or `revise` (supports `--allow-redecision-after-adoption` for explicit post-adoption re-decisions). Never edit `record.json` by hand.
5. **Keep outcome checks on schedule:** Set `experiment.check_by` (`--check-by YYYY-MM-DD`) when recording a decision, and run `scripts/pollard_record.py due <path>` weekly to review due and undated outcome checks.

## Hard Invariants

1. **Two-stage `5C` posture:** Deliberate pre-decision via cross-lab-audited interactive tradeoffs; use `pollard/0.2` + `/pollard:pollard` primarily as the compact (`~40–80` lines) post-decision receipt & `adoption -> outcome` tracker (`decision: null` remains supported when explicitly wanted).
2. **Never hand-author raw JSON from scratch:** Always scaffold with `scripts/pollard_record.py init` and transition receipts with `record-decision` / `record-adoption` / `record-outcome` / `revise`.
3. **Receipt-locked states & causal order:** `adoption` and `outcome` MUST remain `"UNKNOWN"` until verified receipts exist and observation windows close; `outcome` cannot leave `"UNKNOWN"` while `adoption` is `"UNKNOWN"`; `decision.decided_at <= adoption.observed_at` is enforced unless `--allow-redecision-after-adoption` is explicitly passed (and `pollard_validate.py` flags inversions with `decision_after_adoption`).
4. **Separate accounting, zero consensus scores:** Track `distinct_reviewers` and `distinct_evidence_origins` separately; never emit `consensus`, `merged`, `weighted_score`, or `numeric_score`.
5. **Council parked:** Multi-agent council stays **PARKED** until it beats the single-investigator baseline on `>= 4` unseen cases with independent readers, median review time within `+10%`, and no higher spend.
6. **Public hygiene:** Synthetic fixtures only in repository examples and tests; zero local user home paths, private hostnames, or personal emails.
