# Skaffen → Alephspect → Pollard Read-Only Feedback Contract (`pollard-skaffen-feedback/0.1`)

> Status: Draft v0.1 | Scope: Read-only summarized trajectory feedback into Pollard / FluxBench evaluation | Authority: `Alephspect` owns learning loops; `Alephrank` owns routing; `Clavain` owns policy & gates

## 1. Purpose

This contract defines the strictly read-only, privacy-bounded handoff by which **approved, attributable, summarized Skaffen execution trajectories** owned by **`Alephspect`** feed **Pollard** evaluation (`FluxBench` calibration and `pollard/0.2` `outcome` receipts).

It closes the empirical feedback loop ("did a Pollard recommendation or FluxBench qualification actually reduce defect escape in downstream Skaffen runs?") without granting Pollard access to raw transcripts, learning-loop state, routing weights, or policy gates.

## 2. Read-Only Authority Boundary

| Component | Owned Authority | Explicitly Forbidden Cross-Boundary Actions |
|---|---|---|
| **`Skaffen`** | Agent runtime execution and raw trajectory capture | Never writes directly to Pollard records or FluxBench calibration state |
| **`Alephspect`** | Trajectory redaction, cohort aggregation, learning loops, and publishing approved summary snapshots | Sole producer of `pollard-skaffen-feedback/0.1` summary payloads |
| **`Alephrank`** | Model routing, tier selection, and dispatch weights | Pollard never mutates `Alephrank` routing tables or model weights |
| **`Clavain`** | Enforcement policy, workflow orchestration, and merge/release gates | Pollard never approves, blocks, or alters `Clavain` gates |
| **`Pollard` (`interflux` / `FluxBench`)** | **Read-only consumer** of approved `Alephspect` summaries to evaluate `experiment.falsifier` predicates, report defect-escape deltas, and attach verified `pollard/0.2` `outcome` receipts | Zero raw trajectory reads, zero writes to `Alephspect`/`Alephrank`/`Clavain`, zero autonomous routing or threshold promotion without owner approval |

## 3. Hard Exclusion: Zero Raw Trajectory Ingestion

Pollard consumers (`FluxBench` evaluators, `pollard/0.2` outcome reporters, and review tooling) MUST reject any input containing raw Skaffen execution traces. The following artifacts are **strictly excluded** from the feedback boundary:

- Raw user prompts, system prompts, or chain-of-thought transcripts.
- Raw tool invocations, shell command stdout/stderr, file diffs, or source snippets.
- Secrets, tokens, API keys, credentials, private hostnames, local filesystem paths, or personal identifiers/emails.
- Unapproved or ad-hoc trajectory exports not minted by `Alephspect` under a declared `summary_id`, `payload_sha256`, and `alephspect_window`.

Only aggregated, approved cohort summaries conforming to Section 4 may cross into Pollard evaluation.

## 4. Required Attribution & Provenance Schema

Every `Alephspect` summary consumed by Pollard MUST be a strict JSON object (`duplicate keys`, `NaN`/`Infinity`, and unknown fields rejected fail-closed) containing the following required fields:

| Field | Type | Required | Contract |
|---|---|---|---|
| `schema_version` | `string` | Yes | Exact string `"pollard-skaffen-feedback/0.1"` |
| `summary_id` | `string` | Yes | Stable immutable `Alephspect` summary identifier (`^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$`). Referenced in `pollard/0.2` `outcome.evidence_ref` using the single canonical format `"alephspect:<summary_id>"` (never bare `<summary_id>`). |
| `payload_sha256` | `string` | Yes | 64 lowercase hexadecimal SHA-256 digest (`^[0-9a-f]{64}$`) binding the canonical summary payload, computed over sorted-key compact UTF-8 JSON (`separators=(",", ":")`, `ensure_ascii=True`) of the summary object with `payload_sha256` omitted. Consumers MUST recompute and verify exact match under Section 5.1. |
| `approved_by` | `string` | Yes | Accountable publishing role (e.g., `"alephspect-steward"`; never a personal email or `@handle`) |
| `generated_at` | `string` | Yes | Strict RFC 3339 UTC timestamp (`YYYY-MM-DDTHH:MM:SSZ`) |
| `alephspect_window` | `object` | Yes | `{start_utc, end_utc, window_id}` with strict RFC 3339 UTC bounds (`start_utc < end_utc`) naming the exact aggregation window |
| `model_family` | `string` | Yes | Normalized model family evaluated (e.g., `"claude-opus"`, `"claude-sonnet"`, `"gpt-6"`, `"gemini-neon"`) |
| `task_class` | `string` | Yes | Stable Skaffen task taxonomy label (e.g., `"code-review"`, `"bugfix"`, `"migration"`, `"spec-audit"`) |
| `cohort_size` | `integer` | Yes | Total eligible Skaffen runs in the window (`>= 0`; sufficiency threshold enforced in Section 5.2) |
| `coverage_rate` | `number` | Yes | Finite fraction in `[0.0, 1.0]` of eligible runs in `alephspect_window` with complete outcome labels |
| `missing_data_rate` | `number` | Yes | Finite fraction in `[0.0, 1.0]` of eligible runs missing outcome telemetry, abandoned before verdict, or dropped during redaction |
| `selection_bias_notes` | `string` | Yes | Non-empty explicit statement of cohort filters, opt-in skew, retry censoring, or task-mix shifts (zero-width `Cf`-only strings rejected) |
| `defect_escape_delta` | `object` | Yes | `{metric_name, polarity, baseline_rate, observed_rate, delta}` comparing post-adoption defect escape against the pinned baseline (all rates/deltas finite numbers; no composite opaque score). **`delta` is strictly defined as `observed_rate - baseline_rate`** (tolerance `<= 1e-9`). **`polarity` MUST be `"lower_is_better"` or `"higher_is_better"`**: for `"lower_is_better"` metrics (e.g., `post_merge_p1_escape_rate`, `revert_rate`), `delta < 0` is an improvement and `delta > 0` is a regression; for `"higher_is_better"` metrics (e.g., `defect_detection_recall`, `verified_fix_rate`), `delta > 0` is an improvement and `delta < 0` is a regression. |
| `pollard_record_id` | `string \| null` | No | Optional `pollard/0.2` record `id` whose `experiment.falsifier` is being evaluated |
| `insight_ref` | `string \| null` | No | Optional `Citadel` / Beads / `Autarch` `Insight.ID` receipt link |

## 5. Fail-Closed Rejection vs. Insufficient-Evidence Gates

Consumers MUST evaluate payloads in two strictly separated stages so malformed or unverified artifacts can never mint a `pollard/0.2` outcome receipt.

### 5.1 Hard Payload Rejection (Malformed, Unverified, or Boundary Violation — Emit NO Outcome Receipt)

If **any** condition below fails, the consumer MUST hard-reject the payload fail-closed, refuse any `FluxBench` calibration update, and emit **NO** `pollard/0.2` outcome receipt (leaving `outcome` at `"UNKNOWN"` or its prior valid state):

| Gate | Hard Rejection Condition | Required Fail-Closed Action |
|---|---|---|
| **Schema & strict JSON** | Duplicate keys, unknown fields, missing required fields, non-finite numbers (`NaN`/`Infinity`), invalid RFC 3339 UTC timestamp, or `start_utc >= end_utc` | Hard reject payload; emit **NO** outcome receipt |
| **Payload integrity digest** | Missing, malformed, or mismatched `payload_sha256` against canonical summary JSON | Hard reject payload; emit **NO** outcome receipt |
| **Domain bounds** | `cohort_size < 0` (or non-integer), `coverage_rate` or `missing_data_rate` outside `[0.0, 1.0]`, invalid `polarity` (not `"lower_is_better"` or `"higher_is_better"`), or `abs(delta - (observed_rate - baseline_rate)) > 1e-9` | Hard reject payload; emit **NO** outcome receipt |
| **Consistency check** | `coverage_rate + missing_data_rate > 1.000001` | Hard reject payload as malformed; emit **NO** outcome receipt |
| **Bias disclosure** | Missing, blank, or Unicode `Cf`-only `selection_bias_notes` | Hard reject payload; emit **NO** outcome receipt |
| **Raw-trace exclusion** | Presence of forbidden raw fields (`raw_prompts`, `raw_trajectory`, `tool_outputs`, `transcript`, `messages`) or raw PII/secrets | Hard reject payload fail-closed; emit hygiene/boundary violation alert and **NO** outcome receipt |

### 5.2 Statistical Sufficiency Thresholds (Valid Verified Payload With Insufficient Evidence — `"inconclusive"`)

Only **after** a summary payload passes **all** Section 5.1 validity, integrity (`payload_sha256`), and boundary checks may Pollard check statistical sufficiency:

| Gate | Sufficiency Refusal Condition | Required Fail-Closed Action |
|---|---|---|
| **Coverage floor** | `coverage_rate < 0.80` (within valid `[0.0, 1.0]`) | Refuse calibration update and refuse `helped`/`neutral`/`regressed`; if recording a receipt, set `pollard/0.2` `outcome.status = "inconclusive"` (or leave `"UNKNOWN"`) |
| **Missing-data ceiling** | `missing_data_rate > 0.20` (within valid `[0.0, 1.0]`) | Refuse calibration update and refuse `helped`/`neutral`/`regressed`; if recording a receipt, set `pollard/0.2` `outcome.status = "inconclusive"` |
| **Minimum cohort** | `cohort_size < 10` (valid integer `0 <= cohort_size < 10`) | Refuse calibration update and refuse `helped`/`neutral`/`regressed`; if recording a receipt, set `pollard/0.2` `outcome.status = "inconclusive"` |

When any Section 5.2 threshold trips, Pollard MUST NOT interpolate missing runs, lower thresholds ad hoc, or promote a `FluxBench` threshold/challenger based on partial data.

## 6. Integration With `pollard/0.2` and `FluxBench`

1. **Testing `experiment.falsifier`:** A reviewer or offline evaluator first verifies all Section 5.1 integrity and schema gates (including `payload_sha256` and `delta = observed_rate - baseline_rate` with `polarity`), then evaluates Section 5.2 sufficiency gates before comparing `defect_escape_delta` against the concrete kill/revert predicate in `pollard/0.2` `experiment.falsifier`.
2. **Receipt-locked outcome recording:** Only after a `pollard/0.2` record already holds a verified `adoption` receipt (`adopted` or `modified`) AND the `Alephspect` summary passes every Section 5.1 check may the investigator record a post-adoption outcome via `scripts/pollard_record.py record-outcome`:
   - `evidence_ref`: canonical format `"alephspect:<summary_id>"` (matching Section 4).
   - `status`:
     - **Section 5.1 failure:** Do **NOT** call `record-outcome` and emit **NO** outcome receipt.
     - **Section 5.1 pass + any Section 5.2 threshold tripped (or ambiguous evidence):** MUST record `"inconclusive"` (or leave `"UNKNOWN"`).
     - **Section 5.1 pass + all Section 5.2 thresholds met:** `"helped"`, `"neutral"`, `"regressed"`, or `"inconclusive"` according to `defect_escape_delta.polarity`, `delta = observed_rate - baseline_rate`, and `experiment.falsifier`.
3. **`FluxBench` calibration reporting:** Pollard reports defect-escape deltas (`metric_name`, `polarity`, `baseline_rate`, `observed_rate`, `delta`) alongside `payload_sha256`, `model_family`, `task_class`, `cohort_size`, `coverage_rate`, `missing_data_rate`, and `selection_bias_notes` as read-only diagnostic reports. Any change to `FluxBench` thresholds, `Alephrank` routing, or `Clavain` policy requires an explicit decision by the owning subsystem.

## 7. Synthetic Example Payload

```json
{
  "schema_version": "pollard-skaffen-feedback/0.1",
  "summary_id": "ALSP-2026W51-CODE-REVIEW-01",
  "payload_sha256": "166ef0e4e5079ac4b55ab9d9124d25c392b6dc00b2fa0e6aceb51b960d658e00",
  "approved_by": "alephspect-steward",
  "generated_at": "2026-12-19T18:00:00Z",
  "alephspect_window": {
    "window_id": "2026-W51",
    "start_utc": "2026-12-12T00:00:00Z",
    "end_utc": "2026-12-19T00:00:00Z"
  },
  "model_family": "claude-sonnet",
  "task_class": "code-review",
  "cohort_size": 42,
  "coverage_rate": 0.905,
  "missing_data_rate": 0.095,
  "selection_bias_notes": "Excludes 4 aborted runs from offline sandbox timeouts; includes only repositories with post-merge CI telemetry enabled.",
  "defect_escape_delta": {
    "metric_name": "post_merge_p1_escape_rate",
    "polarity": "lower_is_better",
    "baseline_rate": 0.12,
    "observed_rate": 0.07,
    "delta": -0.05
  },
  "pollard_record_id": "POLL-EXAMPLE-1",
  "insight_ref": "BEAD-123"
}
```
