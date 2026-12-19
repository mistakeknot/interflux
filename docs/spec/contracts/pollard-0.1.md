# Pollard 0.1 Record Contract (`pollard/0.1`)

> Status: Draft v0.1 | Scope: Read-only claim-to-outcome companion contract | Authority: Caller owns verdicts and gates

## Overview

`pollard/0.1` is a minimal, strictly read-only JSON contract answering one question: **"How do we know a recommendation helped?"**

It is required only for **contested claims** (pairing with Autarch `Insight` records or `interflux` review outputs via optional `insight_ref`) and is checked by an offline, deterministic validator (`scripts/pollard_validate.py`) with zero model calls, zero agent dispatches, and zero numeric convergence scores.

## Authority Boundaries

- **Read-only:** Pollard validates records and counts distinct reviewers vs. distinct evidence origins. It never writes host verdicts, modifies code, or approves merges/releases.
- **Caller-owned verdicts & gates:** The host (`interflux`, `intersynth`, `Clavain`, or `Citadel`) retains ownership of decisions, verdicts, and gates.
- **Public hygiene:** Repository tests and examples use synthetic fixtures only.

## Schema (`pollard/0.1`)

All JSON inputs are parsed fail-closed (duplicate object keys, non-finite numbers `NaN`/`Infinity`, oversized integers, deep recursion, and unknown fields are rejected without unhandled tracebacks). All timestamps must be strict RFC 3339 UTC (`YYYY-MM-DDTHH:MM:SS[.frac](Z|+00:00)`).

### Top-Level Fields

| Field | Required | Contract |
|---|---|---|
| `schema_version` | Yes | Exact string `"pollard/0.1"` |
| `id` | Yes | Stable identifier (`^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$`, fullmatch) |
| `as_of` | Yes | Strict RFC 3339 UTC timestamp |
| `owner` | Yes | Accountable **role** string (not a personal email or `@handle`) |
| `visibility` | Yes | `"private" \| "internal" \| "public"` |
| `question` | Yes | Non-empty decision or research question |
| `insight_ref` | No | Optional link to an Autarch `Insight.ID` (`string \| null`) |
| `sources` | Yes | Non-empty array of pinned source objects |
| `claims` | Yes | Non-empty array of claim objects |
| `positions` | No | Optional array of unmerged stance objects (never merged; no `consensus` field) |
| `recommendation` | Yes | `{id, summary, claim_ids[]}` referencing valid `claims[].id` |
| `decision` | Yes | `null` (pending) or receipt `{receipt_id, decided_at, status, authority}` |
| `experiment` | Yes | `{prediction, falsifier}` (optional role-only `owner`, `status`) |
| `adoption` | Yes | `"UNKNOWN"` or receipt `{status: "adopted"\|"modified"\|"rejected", receipt_id, observed_at, evidence_ref}` |
| `outcome` | Yes | `"UNKNOWN"` or receipt `{status: "helped"\|"neutral"\|"regressed"\|"inconclusive", receipt_id, observed_at, evidence_ref}` |
| `status_changes` | No | Optional array of `{objection_id, from_status, to_status, reason, changed_at}` |

### Nested Objects

- **`sources[]`:** `{id, uri, version, sha256, assessment}` plus optional `snapshot_path` (relative path under `--sources-root` when `uri` is external) and optional `origin_id` (defaults to `sha256` for evidence-origin deduplication). `sha256` must be 64 lowercase hex characters. Identical `sha256` values cannot declare conflicting `origin_id` values and always collapse to one evidence origin.
- **`claims[]`:** `{id, statement, kind, supports[], evidence_kind, confidence, counter[], limits[]}` plus optional `reviewers[]`:
  - `kind`: `"fact" | "inference" | "recommendation_premise" | "prediction" | "risk"`
  - `supports[]`: non-empty list of `"<source_id>@L<start>"` or `"<source_id>@L<start>-L<end>"` (`L` prefix optional, 1–9 digit line numbers, `1 <= start <= end`). Lines are counted strictly by LF (`\n`, plus one for a non-empty unterminated tail) to match git/editors.
  - `evidence_kind`: `"direct_observation" | "reproduced_test" | "primary_source" | "secondary_source" | "inference" | "unverified"`
  - `confidence`: `"low" | "medium" | "high" | "unknown"`
  - `counter[]`: **required non-empty** list of `{id, summary}` (optional `status`, `author`, `model_family`, `source_ref`). Counter IDs are unique across the record. Allowed `status`: non-terminal (`"open"`, `"deferred"`) or terminal (`"addressed"`, `"refuted"`, `"superseded"`, `"withdrawn"`).
  - `limits[]`: required list of non-empty qualification strings (empty list emits a warning).
- **`positions[]`:** `{id, author, stance, prediction, test}` (optional `model_family`). Any `consensus`, `merged`, `merged_from`, `weighted_score`, or `numeric_score` field is rejected.

## Deterministic Offline Validator Invariants

`scripts/pollard_validate.py` enforces five hard invariants:

1. **Pinned pointer resolution:** Every `supports[]` (and counter `source_ref`) resolves to a declared `source_id`. When `--sources-root` is provided, every declared source's local file must stay strictly inside `--sources-root` (no `..`, absolute path, NUL/surrogate, or symlink escape), match `sha256` byte-for-byte, and cover `1 <= start <= end <= total_lines` (LF-counted). When `--sources-root` is omitted, the report explicitly sets `sources_verified: false` and emits a warning.
2. **Counter and falsifier requirement:** Every claim has `>= 1` counter/objection; every recommendation has a non-empty `experiment.prediction` and `experiment.falsifier`.
3. **Receipt-locked adoption and outcome:** Neither `adoption` nor `outcome` may leave `"UNKNOWN"` without a structured receipt (`receipt_id`, strict RFC 3339 UTC `observed_at`, `evidence_ref`). No receipt (`decision.decided_at`, `adoption.observed_at`, `outcome.observed_at`) may postdate `as_of`. `outcome` cannot leave `"UNKNOWN"` while `adoption` is `"UNKNOWN"`, cannot predate `adoption.observed_at`, and cannot claim `"helped"` when `adoption.status == "rejected"`.
4. **Objection & claim continuity across versions (`--previous`):** `--previous` must load a valid `pollard/0.1` JSON object with matching `id` and strictly earlier `as_of` (JSON `null` or non-objects fail closed). `status_changes[]` is append-only across revisions (prior entries from `previous.status_changes` must be preserved unchanged, and IDs from prior history remain valid). Each new `status_changes[]` step must satisfy `previous.as_of < changed_at <= current.as_of` and form a valid chronological chain. An objection may be removed from `claims[].counter[]` only when it was already in a terminal status (`addressed`, `refuted`, `superseded`, `withdrawn`) in `previous` (without reopening) or its new chain ends in a terminal status. Retained objections keep their `claim_id`, `summary`, and `author` immutable under the same ID, and retained claims keep their `statement` immutable under the same ID.
5. **Separate reviewer vs. evidence-origin accounting:** Distinct reviewers (`positions[].author`, `claims[].counter[].author`, `claims[].reviewers[]`), distinct model families, and distinct evidence origins (unified transitively across all declared sources by `sha256` and `origin_id`, then counted over cited sources) are reported separately with zero composite numeric scoring.

## Graduation Bar for Parked Mechanisms

Any heavier mechanism (multi-lens council, selective planner, draft adjudication, semantic decomposition, or local-model assistance) stays outside `pollard/0.1` until it beats the single-investigator baseline on **>= 4 unseen cases** with independent readers, median human review time within **+10%**, and **no higher spend**.
