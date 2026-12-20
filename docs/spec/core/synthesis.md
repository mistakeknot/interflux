# Findings Synthesis

> flux-drive-spec 1.0 | Conformance: Core

## Overview

The synthesis phase validates agent outputs, deduplicates findings across agents, tracks convergence, computes a deterministic verdict, and generates both structured (findings.json) and human-readable (summary.md) reports. Index-first collection optimizes performance by parsing structured Findings Indexes before reading prose bodies.

## Specification

### Step 1: Output Validation

Before processing any agent output, validate each file:

1. Check file starts with `### Findings Index` (first non-empty line after metadata)
2. Verify index entries match pattern: `- SEVERITY | ID | "Section" | Title`, where `SEVERITY` is one of `P0`, `P1`, `P2`, `P3`, or `IMP`
3. Check for `Verdict:` line after index entries
4. Classify output state:

| State | Condition | Action |
|-------|-----------|--------|
| **Valid** | Findings Index parsed successfully | Proceed to collection |
| **Error** | Contains "Verdict: error" | Exclude from convergence calculation |
| **Malformed** | File exists but index unrecognizable | Use prose fallback (extract from Summary/Issues) |
| **Missing** | File doesn't exist or empty | Treat as "no findings" |

**Accepted Findings Index severities:**

| Severity | Routing in `findings.json` | Impact on Verdict | Notes |
|----------|----------------------------|-------------------|-------|
| `P0` | `findings[]` | Triggers `risky` | Critical / blocking issue |
| `P1` | `findings[]` | Triggers `needs-changes` (when no `P0`) | Important issue to fix before merge |
| `P2` | `findings[]` | Does not affect verdict | Moderate quality or maintenance issue |
| `P3` | `findings[]` | Does not affect verdict | Minor polish or suggestion |
| `IMP` | `improvements[]` | Does not affect verdict | Non-blocking improvement suggestions (e.g., `- IMP \| IMP-1 \| "Section" \| Title`) and unverified items. In particular, `fd-safety` emits `needs-validation` items as `IMP NV-n` lines (`- IMP \| NV-<n> \| "Section" \| Needs validation: <title> (confirm by: <fact or test>)`) so they survive index-only reading without carrying a `P`-severity or moving the verdict. |

**Structural grounding scope (`scripts/verify-synthesis-grounding.sh`):** Post-synthesis grounding matches `P`-prefixed severities (`P0`–`P3`) only via its mawk-compatible anchored bullet regex `/^-[ \t]*[Pp][0-9]+[ \t]*\|/` (documented in the script header as `^-\s*([Pp][0-9]+)\s*\|`) and verifies only `findings.json`'s `.findings[]` entries. `IMP` index lines (including `fd-safety`'s `IMP | NV-<n>` lines) are routed to `.improvements[]` and are outside `verify-synthesis-grounding.sh`'s grounding corpus.

Report validation results: "5/6 agents returned valid Findings Index, 1 failed"

> **Why this works:** Early validation prevents cascading failures. An agent that crashed mid-execution should not poison the synthesis process or distort convergence statistics.

### Step 2: Findings Collection

Use a two-tier collection strategy:

**Tier 1 — Structured Index (default):**
- Read Findings Index from each valid agent output (~30 lines)
- Parse each entry into: `{severity, id, section, title, agent}`
- Build findings map keyed by `section + title_normalized`

**Tier 2 — Prose Fallback (on-demand):**
Read full prose body only when:
- An issue needs more context (user requests details)
- Agents conflict on the same issue
- Output was classified as Malformed (no valid index)

For malformed outputs, extract findings from:
- Summary section: "Key Findings" bullet list
- Issues section: headings as titles, first paragraph as description

> **Why this works:** The Findings Index contains all metadata needed for deduplication, convergence tracking, and verdict computation. Reading hundreds of lines of prose per agent is unnecessary overhead. Prose is loaded lazily when the orchestrator needs deeper context.

**Reference:** `contracts/findings-index.md` for index format specification.

### Step 3: Deduplication

When multiple agents report findings, apply these rules in order:

#### Rule 1: Same file:line + same issue → Merge

When two findings reference the same `file:line` AND describe the same issue (fuzzy title match: Levenshtein distance < 0.3, or 3+ shared keywords):
- Merge into a single finding
- Credit all reporting agents in the `agents` array
- Use the highest severity across agents
- Preserve all descriptions in the `descriptions` map

#### Rule 2: Same file:line + different issues → Keep separate, tag co-located

When two findings reference the same `file:line` but describe different issues:
- Keep as separate findings (they are distinct problems)
- Tag both with `"co_located": true` and `"co_located_with": ["<other_finding_id>"]`
- Co-location is informational — it suggests the code region needs attention

#### Rule 3: Same issue + different locations → Keep separate, cross-reference

When two findings describe the same issue (fuzzy title match) but at different `file:line` locations:
- Keep as separate findings (each location needs its own fix)
- Add `"cross_references": ["<other_finding_id>"]` to each
- Cross-references help the user see the pattern across locations

#### Rule 4: Conflicting severity → Use highest

When agents disagree on severity for the same issue:
- Use the most severe rating for verdict computation
- Record all positions: `"severity_conflict": {"fd-architecture": "P1", "fd-quality": "P2"}`
- Note the conflict in the summary report

#### Rule 5: Conflicting recommendations → Preserve both with attribution

When agents disagree on the recommended fix for the same issue:
- Include both recommendations in the `descriptions` map, keyed by agent name
- Do NOT pick a winner — the user decides which recommendation to follow
- Note the conflict in the summary report

#### Matching and merging

**Match duplicates** by comparing:
- Exact section match: `issue1.section === issue2.section`
- Fuzzy title match: Levenshtein distance < 0.3, or shared keywords (3+ words in common)
- File:line match (when available): exact string match on `file:line` reference

**Keep the most specific version** when merging:
- Prefer Project Agent > Plugin Agent (deeper project context)
- Prefer longer description over shorter (more detail)
- Preserve all agent attributions in merged metadata

**Merged metadata example:**
```json
{
  "id": "P1-1",
  "severity": "P1",
  "agents": ["fd-architecture", "fd-safety"],
  "section": "Authentication",
  "title": "Session tokens stored in localStorage",
  "convergence": 2,
  "co_located": false,
  "cross_references": [],
  "descriptions": {
    "fd-architecture": "...",
    "fd-safety": "..."
  }
}
```

> **Why this works:** Explicit rules prevent ambiguity in edge cases. Rule 1 prevents double-counting. Rule 2 preserves distinct problems that happen to share a location. Rule 3 captures recurring patterns without losing location specificity. Rules 4-5 handle disagreements transparently.

### Step 4: Convergence Tracking

For each deduplicated finding, count how many agents independently reported it.

**Convergence metric:** `N/M agents` where:
- N = number of agents that reported this finding
- M = number of agents that completed successfully (excludes Error state)

**Confidence levels:**

| Convergence | Confidence | Interpretation |
|-------------|------------|----------------|
| 3+ agents | High | This is a real issue — multiple perspectives agree |
| 2 agents | Medium | Likely real, worth addressing |
| 1 agent | Low | May be false positive or domain-specific concern |

**Adjustment for Cross-Family Convergence:**

When agents are dispatched across multiple model families (e.g., Claude + DeepSeek via OpenRouter), track how many distinct `model_family` values contributed to each finding's convergence:

```
cross_family_convergence = count(distinct model_family values among agents reporting this finding)
```

Cross-family agreement is stronger evidence than same-family agreement because different training pipelines produce genuinely independent assessments. Apply a 1.5x weight multiplier:

```
weighted_convergence = same_family_count + (cross_family_bonus * 1.5)
where cross_family_bonus = cross_family_convergence - 1  (0 if single family)
```

Example: A finding reported by 3 agents (2 Claude + 1 DeepSeek):
- Raw convergence: 3
- Cross-family convergence: 2 (claude, deepseek)
- Weighted convergence: 2 + (1 × 1.5) = 3.5

Include `cross_family_convergence` in findings.json. When all agents share a model family, this field is 1 (or 0 if single agent) and the weight multiplier has no effect. For multi-track reviews, where that no-op would let same-family tracks look independent, see Step 4b.

**Verification flagging for non-top-tier providers:**

When a P0 or P1 finding is single-source AND the reporting agent's `model_family` is not the top-tier provider (as defined in `agent-roles.yaml`), tag the finding with `"verification_recommended": true`. This flags potentially hallucinated high-severity findings from cheaper models for manual or automated verification.

**Adjustment for Early Stop:**

If the orchestrator stopped after Stage 1 (shallow analysis sufficient):
- M reflects only Stage 1 agents: `M = agents_launched_stage1`
- Report: "Early stop after Stage 1: 4 agents ran, 4 agents skipped as unnecessary"
- Don't penalize convergence: 3/4 with early stop is as valid as 3/8 with full pipeline

**Adjustment for Content Routing (Slicing):**

When agents received different content slices:
- Adjust M per-finding to only count agents that saw relevant content
- Example: Architecture agent got full diff, Safety agent got only auth files
  - For a performance finding in rendering code: M excludes Safety agent (didn't receive that content)
  - For an auth finding: M includes both agents (both saw auth code)
- Tag out-of-scope findings: If an agent flags something in context content (not priority slice), tag as "out-of-scope observation" with lower confidence

> **Why this works:** Naive convergence counting breaks under content routing. An agent that didn't receive the relevant files cannot be counted as "didn't find the issue" — it never had the opportunity. Adjusting M per-finding makes convergence statistics honest and meaningful.

**Implementation notes:**
- Track content routing decisions in orchestrator metadata: `{agent: string, files_received: string[]}`
- When computing convergence for a finding in `file.ts:42`, check which agents received `file.ts`
- Adjust M dynamically: `M = agents_completed.filter(a => a.files_received.includes(finding.file)).length`

### Step 4b: Cross-Track Convergence Weighting (flux-review)

Multi-track reviews (`skills/flux-review-engine`) merge several independent flux-drive runs ("tracks") and treat findings that recur across tracks as convergent. Tracks differ in *semantic distance* (adjacent → esoteric lenses) but normally share one base model family, so cross-track agreement is the same correlated-error case the cross-family multiplier above exists to discount — and on a single-family run that multiplier is a no-op. A raw head-count of tracks MUST NOT drive the cross-track confidence label (issue #52).

**Model-family signal.** Each track's family set comes only from that track's `findings.json` provenance (`findings[].provenance[agent].model_family`, else flat `findings[].model_family`), which the orchestrator injects from dispatch metadata. Family claims in LLM-written synthesis output are ignored. Missing provenance resolves to `convergence.default_model_family` (default `claude`, the family flux-review track reviews route to) and is reported as unresolved — it can never add independence.

**Weighting.** For a convergent finding, group contributing tracks by model family (a track counts once per distinct family among its contributing agents). With `n_f` tracks in family `f`:

```
credit(f) = 1 + same_family_track_bonus × (n_f − 1)
weighted  = credit(f1) + cross_family_weight × Σ_{f ≠ f1} credit(f)
            f1 = family with highest credit (ties: alphabetical)
```

This is the single-run formula (`same_family_count + cross_family_bonus × 1.5`) with the same-family count replaced by a de-correlated credit: N same-family tracks ≈ one source plus a modest bonus for distinct semantic distances; each additional family gets the same 1.5x cross-family multiplier as Step 4.

| Knob (`config/flux-review/defaults.yaml` `convergence:`) | Default |
|---|---|
| `cross_family_weight` | 1.5 (same as Step 4) |
| `same_family_track_bonus` | 0.25 |
| `high_threshold` | 2.5 |
| `medium_threshold` | 1.5 |
| `default_model_family` | `claude` |

**Labels.**

| Condition | Label |
|---|---|
| < 2 tracks | `Single-track` (not convergent) |
| All contributing tracks share one family | `Correlated` — never `High`, whatever the count |
| `weighted ≥ high_threshold` | `High` |
| `weighted ≥ medium_threshold` | `Medium` |
| otherwise | `Low` |

Examples (defaults): 3/3 tracks, all `claude` → 1.5, `Correlated`. 2 tracks, `claude` + `deepseek` → 2.5, `High`. 3 tracks, 2 `claude` + 1 `deepseek` → 1.25 + 1.5 = 2.75, `High`. With the default bonus the single-family maximum (4 tracks) is 1.75, so `High` always requires at least two families.

**Standing caveat.** When every convergent track in the review shares one model family, the synthesis MUST carry a caveat stating that cross-track agreement is correlated evidence from a shared base model, not independent corroboration.

**Reference implementation.** `scripts/cross_track_convergence.py REVIEW_DIR [--write-synthesis FILE]` reads `REVIEW_DIR/cross-track-convergence.json` (convergent clusters written by the synthesis subagent: `{"clusters": [{"id", "title", "tracks": {"<letter>": [{"agent", "finding_id"}]}}]}`) and each `REVIEW_DIR/track-{letter}/findings.json`, writes `cross-track-convergence.scored.json`, and inserts the weighted table and caveat under the synthesis's `## Cross-Track Convergence` heading.

Hearsay weighting (`config/flux-drive/reaction.yaml` `hearsay_detection`) is a within-run reaction-round concept and does not apply across tracks: tracks run blind to each other.

### Step 4a: Low-Confidence Gate (Option A)

A same-family kappa audit (`docs/research/interspect-audit/2026-07-16-judge-kappa-phase1.md`) found a single judge disagrees with itself on severity tier roughly 1 time in 4 — worst right at the P0/P1 and P1/P2 boundaries. Two categories of finding carry that specific risk and get flagged `"low_confidence": true` in findings.json:

1. **Severity boundary.** The finding has a `severity_conflict` (Rule 4: agents disagreed on severity for the same issue). A disagreement between judges is direct evidence the call sits near a tier boundary.
2. **Single-judge P0/P1.** `convergence == 1` (only one agent reported it) AND its severity is `P0` or `P1`. One judge's high-severity call, with no second opinion, is exactly the untested case the audit couldn't distinguish from noise.

This is orthogonal to the existing `confidence` field (which is purely a convergence-count display value) and to `verification_recommended` (which flags single-source findings from a *non-top-tier provider*, regardless of severity). A finding can be `low_confidence` without triggering either of those, and vice versa.

**This gate does not re-judge anything** — no new dispatch rounds, no anchoring examples. It only marks the finding; verdict computation (Step 5) is unaffected — a low-confidence P0 still makes the run `risky`. What changes is downstream: any evidence recorded against this finding (e.g. `/interspect:interspect-correction` logging that an agent was wrong) MUST pass `low_confidence: true`, the finding's `id`, and a *per-run* `review_id` through to `_interspect_insert_evidence`'s context JSON as `finding_id` and `review_id` (see `interspect/hooks/lib-interspect.sh`). Flux-drive IDs like `P0-1` are positional *within a run* — every run has a `P0-1` — so `review_id` is required to namespace the two into a `review_id:finding_id` key; a bare `finding_id` would otherwise let one run's correction corroborate an unrelated run's same-numbered finding. `review_id` must identify the specific run, not just the target: the flux-drive output-directory basename alone is deliberately stable across reruns of the same target, so two independent reruns share it and would otherwise collide. Callers derive a per-run id by combining that basename with this finding's `synthesis_timestamp` (e.g. via `_interspect_review_id_from_findings` in `interspect/hooks/lib-interspect.sh`) so two runs on the same target never share a `review_id` (round-2 M1). Interspect quarantines that evidence indefinitely — it cannot drive an agent's `agent_wrong` exclusion — until a second, independent signal with a *matching* `override_reason` (another judge's re-judge, or a second person, agreeing on the same kind of correction — a `deprioritized` flag does not corroborate an `agent_wrong` one) corroborates the same `review_id:finding_id`, at which point the gate lifts and it counts normally.

**Automatic disagreement path.** The kernel's `disagreement_resolved` flow (`lib-interspect.sh`'s `_interspect_process_disagreement_event`) emits `disagreement_override` evidence for findings with a `severity_conflict` — exactly the boundary category this gate targets. For the `severity_overridden`/no-`dismissal_reason` branch (`override_reason: severity_miscalibrated`), `chosen_severity` is the mechanical max of the panel's own conflicting ratings (Rule 4 above), decided by a single resolving session with no second judge — the same boundary-noise case the gate exists to catch, not an adjudicated resolution. **This branch is not exempt from the gate**: it is recorded with `low_confidence: true` and gated exactly like a manual correction (round-2 M4), and corroborates only once a second, independent signal with a matching `override_reason` and `review_id` is recorded against the same finding. `resolve.md` does not yet emit a per-run `review_run_id` on these events, so today these rows land without a `review_id` — gated indefinitely, liftable only via an explicit `_interspect_corroborate_evidence` call, never by a second automatic resolution (fail-safe, same as an un-namespaced manual correction). Threading a `review_run_id` through `resolve.md`'s event context is tracked separately; once present, this path corroborates exactly like the manual one. (The remaining dismissal-reason branches — `agent_wrong`, `deprioritized`, `already_fixed`, `not_applicable` — represent an explicit human call on a resolved disagreement and are recorded ungated, as before.)

**Instrumentation for Option B:** `_interspect_low_confidence_gate_stats` reports how many findings were flagged vs. later corroborated. If that ratio stays low over time, it's evidence Option B's anchored multi-round re-judge is worth building; if most flags are noise (rarely corroborated), the cheap gate alone is enough.

### Step 5: Verdict Computation

Compute a deterministic verdict from the highest severity finding:

| Condition | Verdict | Interpretation |
|-----------|---------|----------------|
| Any P0 finding | `risky` | Critical issues present — high risk of breakage/security flaws |
| Any P1 finding (no P0) | `needs-changes` | Important issues present — should address before merging |
| Only P2/P3/IMP entries or none | `safe` | No blocking issues — improvements and `IMP` (including `IMP NV-n` needs-validation) entries do not affect verdict |

**Deterministic guarantee:** Given the same set of findings, always produce the same verdict. No heuristics, no thresholds, no judgment calls.

**Conflict resolution:** If agents disagree on severity for an issue, use the most severe rating for verdict computation.

> **Why this works:** Deterministic verdicts are debuggable and predictable. The orchestrator doesn't need to "think" about whether issues are severe enough — the severity ratings from domain experts (fd-* agents) carry that judgment.

### Step 6: Structured Output — findings.json

Generate a machine-readable summary for programmatic access:

```json
{
  "reviewed": "2026-02-14T08:42:15Z",
  "input": "/root/projects/example/src/auth.ts",
  "input_type": "file",
  "agents_launched": ["fd-architecture", "fd-safety", "fd-correctness", "fd-quality"],
  "agents_completed": ["fd-architecture", "fd-safety", "fd-correctness", "fd-quality"],
  "agents_failed": [],
  "findings": [
    {
      "id": "P1-1",
      "severity": "P1",
      "agents": ["fd-architecture", "fd-safety"],
      "section": "Authentication",
      "title": "Session tokens stored in localStorage",
      "convergence": 2,
      "confidence": "medium",
      "cross_family_convergence": 1,
      "provenance": {
        "fd-architecture": {"provider": "claude", "model_family": "claude", "model_id": "claude-sonnet-4-6"},
        "fd-safety": {"provider": "openrouter", "model_family": "deepseek", "model_id": "deepseek/deepseek-chat"}
      },
      "co_located": false,
      "cross_references": []
    },
    {
      "id": "P0-1",
      "severity": "P0",
      "agents": ["fd-safety"],
      "section": "Input Validation",
      "title": "SQL injection vulnerability in user search",
      "convergence": 1,
      "confidence": "low",
      "cross_family_convergence": 0,
      "provenance": {
        "fd-safety": {"provider": "openrouter", "model_family": "deepseek", "model_id": "deepseek/deepseek-chat"}
      },
      "verification_recommended": true,
      "co_located": true,
      "co_located_with": ["P2-3"],
      "cross_references": ["P0-4"],
      "severity_conflict": {"fd-safety": "P0", "fd-quality": "P1"},
      "low_confidence": true,
      "low_confidence_reasons": ["severity_boundary", "single_judge_p0_p1"],
      "note": "Single-source finding from non-top-tier provider — verify independently"
    }
  ],
  "improvements": [
    {
      "id": "IMP-1",
      "agents": ["fd-quality"],
      "section": "Naming",
      "title": "Inconsistent user vs account terminology",
      "convergence": 1
    },
    {
      "id": "IMP-2",
      "agents": ["fd-quality", "fd-correctness"],
      "section": "Error Handling",
      "title": "Add specific error messages for validation failures",
      "convergence": 2
    }
  ],
  "verdict": "risky",
  "early_stop": false,
  "content_routing_active": false,
  "synthesis_timestamp": "2026-02-14T08:45:32Z"
}
```

**Field definitions:**
- `reviewed`: ISO 8601 timestamp of review initiation
- `input_type`: `"file"` | `"diff"` | `"directory"` | `"document"`
- `agents_completed`: Agents that returned Valid or Malformed outputs (excludes Error/Missing)
- `agents_failed`: Agents that returned Error or Missing outputs
- `findings`: Deduplicated `P0`–`P3` findings (grounded post-synthesis by `scripts/verify-synthesis-grounding.sh` against `P`-severity index bullets `/^-[ \t]*[Pp][0-9]+[ \t]*\|/`)
- `improvements`: Deduplicated `IMP` index entries (non-blocking improvements and `fd-safety` `IMP NV-n` needs-validation items; excluded from verdict computation and from `verify-synthesis-grounding.sh`'s `P`-only grounding check)
- `convergence`: Integer count of agents that reported this finding
- `confidence`: `"high"` (3+) | `"medium"` (2) | `"low"` (1)
- `co_located`: Boolean — does another finding share the same file:line? (Rule 2)
- `co_located_with`: Array of finding IDs at the same location (present when `co_located` is true)
- `cross_references`: Array of finding IDs for the same issue at different locations (Rule 3)
- `severity_conflict`: Object mapping agent names to their severity ratings (present when agents disagree, Rule 4)
- `low_confidence`: Boolean — severity boundary or single-judge P0/P1 call (Step 4a). Present (and `true`) only when flagged; absent otherwise.
- `low_confidence_reasons`: Array, present when `low_confidence` is true — `"severity_boundary"` and/or `"single_judge_p0_p1"`
- `early_stop`: Boolean — was Stage 2 skipped?
- `content_routing_active`: Boolean — did agents receive different content slices?

### Step 7: Human-Readable Summary — summary.md

Write to `{OUTPUT_DIR}/summary.md`:

```markdown
# Review Summary

**Verdict:** risky (4/4 agents completed, 0 failed)

**Input:** `/root/projects/example/src/auth.ts`
**Reviewed:** 2026-02-14 08:42
**Agents:** fd-architecture, fd-safety, fd-correctness, fd-quality

---

## Key Findings

### P0 — Critical Issues (1)
- **SQL injection vulnerability in user search** (1/4 agents: fd-safety)
  Single-agent finding — verify independently before proceeding.

### P1 — Important Issues (1)
- **Session tokens stored in localStorage** (2/4 agents: fd-architecture, fd-safety)
  High confidence — multiple agents agree.

---

## Issues to Address

- [ ] **P0** | SQL injection vulnerability in user search (Input Validation)
- [ ] **P1** | Session tokens stored in localStorage (Authentication)

---

## Improvements Suggested

- **Inconsistent user vs account terminology** (Naming) — fd-quality
- **Add specific error messages for validation failures** (Error Handling) — fd-quality, fd-correctness

---

## Section Heat Map

| Section | Issues | Agents Reporting |
|---------|--------|------------------|
| Input Validation | 1 | fd-safety |
| Authentication | 1 | fd-architecture, fd-safety |
| Naming | 1 | fd-quality |
| Error Handling | 1 | fd-quality, fd-correctness |

---

## Agent Reports

- [fd-architecture](/path/to/output/fd-architecture.md) — 3 findings
- [fd-safety](/path/to/output/fd-safety.md) — 2 findings
- [fd-correctness](/path/to/output/fd-correctness.md) — 1 improvement
- [fd-quality](/path/to/output/fd-quality.md) — 2 improvements

---

## Conflicts

*No severity conflicts detected.*
```

**Section ordering:**
1. Verdict + metadata
2. Key findings (grouped by severity, sorted by convergence descending)
3. Issues to address (checkbox format for action tracking)
4. Improvements suggested (non-blocking recommendations)
5. Section heat map (identify problem areas)
6. Agent reports (links to individual outputs)
7. Conflicts (if any severity disagreements)

### Step 8: Report to User

Present synthesis results in the following format:

```
Review complete — Verdict: risky

4/4 agents completed successfully (0 failed)

Critical Findings (P0):
- SQL injection vulnerability in user search (1/4 agents: fd-safety)
  ⚠️ Single-agent finding — verify independently

Important Findings (P1):
- Session tokens stored in localStorage (2/4 agents: fd-architecture, fd-safety)
  ✓ High confidence — multiple agents agree

Section Heat Map:
Authentication: 1 issue (2 agents)
Input Validation: 1 issue (1 agent)
Naming: 1 improvement (1 agent)
Error Handling: 1 improvement (2 agents)

Full report: /path/to/output/summary.md
Structured output: /path/to/output/findings.json
Individual reports: /path/to/output/{agent}.md
```

**Presentation rules:**
- Always show verdict + agent completion stats first
- Group findings by severity (P0 → P1 → P2 → P3)
- Include convergence counts with confidence indicators
- Flag single-agent P0/P1 findings as needing verification
- Provide file paths to all outputs
- If conflicts exist, note them explicitly

### Error Handling

| Scenario | Detection | Action |
|----------|-----------|--------|
| **Agent timeout** | Output file missing or empty | Check for `.partial` file — use partial results if available, otherwise create error stub: `{agent: "name", status: "timeout", findings: []}` |
| **Malformed output** | Findings Index unparseable | Prose fallback — extract findings from Summary/Issues sections using regex patterns |
| **All agents failed** | `agents_completed.length === 0` | Verdict: `error`. Report: "All agents failed — cannot compute verdict" |
| **No findings** | All agents returned safe verdicts | Verdict: `safe`. Still report improvements if any agent suggested them |
| **Partial agent set** | Early stop or slicing active | Adjust convergence M per finding. Report partial set in summary metadata |
| **Severity conflict** | Same issue, different severities | Use most severe rating. Flag conflict in findings.json and summary.md |

**Partial results contract:**
If an agent times out but wrote a `.partial` file:
- Parse available findings from partial output
- Tag with `"partial": true` in findings.json
- Exclude from convergence denominator M (agent didn't complete)
- Note in summary: "fd-architecture: partial results (timed out)"

> **Why this works:** Graceful degradation. One agent failure shouldn't block the entire synthesis. Partial results are better than no results — they may still contain actionable findings.

## interflux Reference

**Implementation:**
- Synthesis algorithm: `skills/flux-drive/phases/synthesize.md` (365 lines)
- Post-synthesis grounding check: `scripts/verify-synthesis-grounding.sh` (`P`-severity index bullets `/^-[ \t]*[Pp][0-9]+[ \t]*\|/` against `findings.json` `.findings[]`)
- Orchestrator integration: `skills/flux-drive/phases/launch.md` (synthesis trigger)
- Convergence adjustment: Rules defined inline in this spec (Step 4) / `skills/flux-drive/phases/slicing.md` (implementation-level content routing)

**Contracts:**
- Output validation: `contracts/findings-index.md` (index format spec)
- findings.json schema: `skills/flux-drive/phases/synthesize.md` (Step 3.4a)
- Verdict rules: `contracts/findings-index.md` (spec) / `skills/flux-drive/phases/shared-contracts.md` (implementation)

**Domain integration:**
- Research escalation: `skills/flux-research/SKILL.md` (research findings merge into synthesis)
- Agent profiles: `config/flux-drive/domains/*.md` (domain-specific severity guidance)

## Conformance

**MUST:**
- Validate agent outputs before processing (Step 1)
- Parse Findings Index format per `contracts/findings-index.md` (Step 2)
- Implement deduplication across agent outputs (Step 3)
- Compute verdict deterministically from severity levels (Step 5)
- Generate structured output (findings.json or equivalent) (Step 6)
- Handle agent failures gracefully (error stubs, partial results) (Error Handling)

**SHOULD:**
- Track convergence and include counts in summary (Step 4)
- Adjust convergence for partial agent sets and content routing (Step 4)
- Generate human-readable summary (summary.md) (Step 7)
- Provide section heat map showing issue distribution (Step 7)
- Flag severity conflicts when agents disagree (Step 3)

**MUST NOT:**
- Skip output validation (Step 1) before processing agent findings
- Count failed or error-state agents in convergence denominator M
- Ignore severity conflicts when computing verdict — always use the most severe rating

**MAY:**
- Implement additional output formats beyond findings.json (Step 6)
- Provide interactive visualization of findings (Step 8)
- Cache deduplicated findings across multiple reviews (Step 3)
- Use fuzzy matching algorithms beyond Levenshtein distance (Step 3)
- Parallelize output validation and collection (Steps 1-2)
