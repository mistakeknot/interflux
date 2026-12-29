# Pollard 0.2 Record Contract (`pollard/0.2`)

> Status: Draft v0.2 | Scope: Simplified brief-first claim-to-outcome companion contract | Authority: Caller owns verdicts and gates

## Overview

`pollard/0.2` streamlines `pollard/0.1` based on dogfooding and cross-lab audit feedback while keeping `scripts/pollard_validate.py` backward-compatible with valid `pollard/0.1` records. Two shared safety rules apply uniformly to both `pollard/0.1` and `pollard/0.2`: (1) the **16 MiB** (`16,777,216` bytes) hard cap on JSON records and local/git source payloads, and (2) rejection of strings consisting solely of whitespace or Unicode format (`Cf`) characters (such as `U+200B`, `U+FEFF`, `U+2060`) on mandatory text fields including `owner`.

The primary human artifact is a **one-page Markdown brief** (referenced via optional `brief_ref`). The JSON record stays a **short contested-claim appendix** (~40–80 lines) covering only decision-bearing claims, their line-pinned sources, mandatory limits, falsifier, explicit next checks, and receipt-locked adoption/outcome state.

## Authority Boundaries

- **Read-only:** Pollard validates records and counts distinct reviewers vs. distinct evidence origins. It never writes host verdicts, modifies code, or approves merges/releases.
- **Caller-owned verdicts & gates:** The host (`interflux`, `intersynth`, `Clavain`, or `Citadel`) retains ownership of decisions, verdicts, and gates.
- **Zero-dependency verification:** Offline, deterministic, zero model calls, zero network access, zero composite numeric scores.
- **Public hygiene:** Repository tests and examples use synthetic fixtures only.

## Changes from `pollard/0.1`

1. **Brief-first compact appendix (`brief_ref`):** Optional top-level `brief_ref` points to a relative Markdown brief (verified inside `--brief-root`, or `--sources-root` if `--brief-root` is omitted). Keep the JSON record focused on contested, decision-bearing claims (~40–80 lines).
2. **One atomic fact per claim:** Statements bundling multiple sentences, semicolon-chained clauses, multiple lines, or exceeding 280 characters emit a deterministic warning so readers can contest individual facts independently.
3. **Optional decision-changing `counter[]` with mandatory `check`:** `claims[].counter` may be omitted or `[]`. Any counter that *is* included must declare a non-empty `check` naming the concrete test or host check that would settle the objection.
4. **Dropped `confidence`:** `claims[].confidence` is removed and rejected fail-closed so investigators cannot stamp `"high"` on unchecked claims.
5. **Required repo/document-level `origin_id`:** Every `sources[]` entry must declare a non-empty `origin_id`. Any value containing any 64-character hexadecimal substring (raw `<64-hex>`, `sha256<64-hex>`, `file<64-hex>`, `sha256:<64-hex>`, `file-sha256:<64-hex>`, `sha256-<64-hex>`, or hex split by Unicode `Cf` chars) is rejected to block per-file hash inflation of evidence-origin counts. `origin_id` values are normalized by stripping Unicode `Cf` characters and outer whitespace before validation, `git_repo` consistency checks, and evidence-origin deduplication/counting; every source sharing the same `git_repo` must declare the same normalized `origin_id`.
6. **Declared `sources_root` inside the record:** Optional top-level relative `sources_root` (no `..`, absolute path, or symlink escape) resolves relative to the record file's directory when CLI `--sources-root` is omitted; an explicit CLI `--sources-root` always overrides it.
7. **Direct git-commit verification:** Public git sources may specify `git_repo` and `git_path` paired with a 40-character lowercase hex commit SHA in `version`. When `--git-repos NAME=PATH` (repeatable) or `--git-root DIR` is passed, the validator handles inaccessible/unreadable repository directories fail-closed (returning structured validation errors without unhandled tracebacks), verifies `version` is a `commit` (`cat-file -t`), verifies `git_path` is a regular file from the commit tree root (`100644`/`100755` via `ls-tree --full-tree -z`, preventing `core.worktree` prefix shifts from bypassing symlink `120000`, gitlink `160000`, or tree `040000` rejection), enforces a **16 MiB** (`16,777,216` bytes) blob size cap via `cat-file -s` before reading, and checks `cat-file -p <commit>:<git_path>` byte-for-byte against `sha256` and LF line count inside a hardened offline git environment (all inherited `GIT_*` stripped, `GIT_NO_LAZY_FETCH=1`, `GIT_ALLOW_PROTOCOL=""`, `GIT_NO_REPLACE_OBJECTS=1`, `safe.bareRepository=explicit`, `core.fsmonitor=false`; under `--git-root`, bare/embedded repositories as well as `.git` symlinks and `.git` `gitdir:`/`commondir` files resolving outside `--git-root` are rejected, while explicit `--git-repos NAME=PATH` continues to support linked worktrees). `snapshot_path` remains supported for private or mutable sources.
8. **Mandatory `limits[]`, `experiment.falsifier`, and explicit `next_checks[]`:** Empty `claims[].limits[]` is upgraded from a warning to an error; `experiment.prediction` and `experiment.falsifier` remain mandatory; optional top-level `next_checks[]` (`{id, description, owner, cost}`) lists cheap unchecked host facts explicitly.

## Schema (`pollard/0.2`)

All JSON inputs and local source/brief files are read non-blocking as regular files fail-closed (FIFOs, sockets, devices, directories, duplicate object keys, non-finite numbers `NaN`/`Infinity`, oversized integers, deep recursion, files exceeding 16 MiB, and unknown fields are rejected without blocking or unhandled tracebacks). All timestamps must be strict RFC 3339 UTC (`YYYY-MM-DDTHH:MM:SS[.frac](Z|+00:00)`). Mandatory text fields strip Unicode format (`Cf`) characters (such as `\u200b`, `\ufeff`, `\u2060`) alongside whitespace when checking non-emptiness. Note that the **16 MiB** file/blob size cap and rejection of `Cf`-only strings (including `owner` and `Cf`-normalized `origin_id`) apply uniformly to `pollard/0.1` records as well.

### Top-Level Fields

| Field | Required | Contract |
|---|---|---|
| `schema_version` | Yes | Exact string `"pollard/0.2"` |
| `id` | Yes | Stable identifier (`^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$`, fullmatch) |
| `as_of` | Yes | Strict RFC 3339 UTC timestamp |
| `owner` | Yes | Accountable **role** string (not a personal email or `@handle`) |
| `visibility` | Yes | `"private" \| "internal" \| "public"` |
| `question` | Yes | Non-empty decision or research question |
| `brief_ref` | No | Optional strictly relative path to the 1-page Markdown brief (`string \| null`; no `..`, absolute path, external URI, or symlink escape; verified inside `--brief-root` or `--sources-root` if supplied) |
| `sources_root` | No | Optional strictly relative directory path (`string \| null`; no `..`, absolute path, external URI, or symlink escape; resolved relative to the record file's directory when CLI `--sources-root` is omitted) |
| `insight_ref` | No | Optional link to an Autarch `Insight.ID` (`string \| null`) |
| `sources` | Yes | Non-empty array of pinned source objects |
| `claims` | Yes | Non-empty array of atomic claim objects |
| `positions` | No | Optional array of unmerged stance objects (never merged; no `consensus` field) |
| `recommendation` | Yes | `{id, summary, claim_ids[]}` referencing valid `claims[].id` |
| `decision` | Yes | `null` (pending) or receipt `{receipt_id, decided_at, status, authority}` |
| `experiment` | Yes | `{prediction, falsifier}` (optional role-only `owner`, `status`, and strict `YYYY-MM-DD` calendar date `check_by`) |
| `next_checks` | No | Optional array of `{id, description, owner, cost}` for cheap unchecked host facts (`owner` must be a role, not an email/`@handle`; unique `id`) |
| `adoption` | Yes | `"UNKNOWN"` or receipt `{status: "adopted"\|"modified"\|"rejected", receipt_id, observed_at, evidence_ref}` |
| `outcome` | Yes | `"UNKNOWN"` or receipt `{status: "helped"\|"neutral"\|"regressed"\|"inconclusive", receipt_id, observed_at, evidence_ref}` |
| `status_changes` | No | Optional array of `{objection_id, from_status, to_status, reason, changed_at}` |

### Nested Objects

- **`sources[]`:** `{id, uri, origin_id, version, sha256, assessment}` plus optional `snapshot_path` and optional paired `git_repo` + `git_path`:
  - `origin_id`: **required** non-empty repo/document-level origin identifier. Any value containing an embedded 64-hex SHA-256 digest is rejected. Identical `sha256` values and sources sharing the same `git_repo` cannot declare conflicting `origin_id` values.
  - `sha256`: 64 lowercase hex characters.
  - `git_repo` + `git_path`: must be provided together. `git_repo` matches `^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$` (no `.`/`..` segments, no leading/trailing `/`, no `//`). `git_path` is a strictly relative POSIX regular-file blob path (no leading/trailing `/`, no `//`, no `\`, no `.`/`..` segments, no control chars; mode must be `100644` or `100755`). When set, `version` must be a 40-character lowercase hex commit SHA pointing to a `commit` object.
  - `snapshot_path`: relative path under `sources_root` for private or mutable sources without a public git commit. When combined with `git_repo`/`git_path`, omitting `--git-repos`/`--git-root` still leaves `sources_verified=false` with an unverified-git-provenance warning.
- **`claims[]`:** `{id, statement, kind, supports[], evidence_kind, limits[]}` plus optional `counter[]` and `reviewers[]`:
  - `confidence`: **removed** (rejected as an unknown/removed field).
  - `statement`: non-empty string. Emits a deterministic warning if it exceeds 280 characters, spans multiple lines, chains clauses with `;` (excluding backticked code spans and HTML entities), or contains multiple sentences (accounting for common abbreviations, conditional `no.` before digits, and sentence boundaries inside quotes/parentheses).
  - `kind`: `"fact" | "inference" | "recommendation_premise" | "prediction" | "risk"`.
  - `supports[]`: non-empty list of `"<source_id>@L<start>"` or `"<source_id>@L<start>-L<end>"` (`L` prefix optional, 1–9 digit line numbers, `1 <= start <= end`, LF-counted).
  - `evidence_kind`: `"direct_observation" | "reproduced_test" | "primary_source" | "secondary_source" | "inference" | "unverified"`.
  - `counter[]`: **optional** (may be omitted, `null`, or `[]`). Every present counter is `{id, summary, check}` plus optional `status`, `author`, `model_family`, `source_ref`. `check` is a **required** non-empty string naming the concrete check that settles the objection. Counter IDs remain unique across the record.
  - `limits[]`: **required non-empty** array of non-empty qualification strings.
- **`positions[]`:** `{id, author, stance, prediction, test}` (optional `model_family`). Any `consensus`, `merged`, `merged_from`, `weighted_score`, or `numeric_score` field is rejected.
- **`next_checks[]`:** `{id, description, owner, cost}`. Unique `id` (`ID_RE`), non-empty `description`, role-only `owner` (no `@`), non-empty `cost`.

## Deterministic Offline Validator Invariants

`scripts/pollard_validate.py` validates both `pollard/0.1` and `pollard/0.2` and enforces:

1. **Pinned source verification (disk snapshots and/or git commits):** Every `supports[]` and `counter[].source_ref` resolves to a declared `source_id`. File/snapshot sources verify byte-for-byte `sha256`, **16 MiB** size limit, and LF line bounds strictly inside `--sources-root` (or declared `sources_root` resolved relative to the record file's directory). Git sources verify commit object type (`git cat-file -t <version>` == `commit`), regular-file mode from the commit tree root (`git ls-tree --full-tree -z` mode `100644`/`100755`, rejecting symlinks `120000`, gitlinks `160000`, and trees `040000`), **16 MiB** size limit (`git cat-file -s`), byte-for-byte `sha256` (`git cat-file -p <commit>:<git_path>`), and LF line bounds against `--git-repos NAME=PATH` or non-bare worktrees under `--git-root DIR` inside an isolated offline git environment (`GIT_*` stripped, `GIT_NO_LAZY_FETCH=1`, `GIT_ALLOW_PROTOCOL=""`, `GIT_NO_REPLACE_OBJECTS=1`, `safe.bareRepository=explicit`, `core.fsmonitor=false`), returning structured errors on unreadable repository directories without tracebacks. `sources_verified` is `true` only when every declared source (including git provenance for every `git_repo`/`git_path` source) is verified with zero errors.
2. **Brief verification:** When `brief_ref` is present and `--brief-root` (or `--sources-root`) is supplied, `brief_ref` must resolve strictly inside that root to a bounded (<= 16 MiB), non-empty UTF-8 regular file without symlink escape.
3. **Mandatory limits, falsifier, and check-backed counters:** Every claim has `>= 1` non-empty limit; every counter (when present) has a non-empty `check`; `experiment.prediction` and `experiment.falsifier` are non-empty (zero-width Unicode `Cf`-only strings rejected).
4. **Receipt-locked adoption and outcome:** Identical fail-closed receipt and causal ordering checks as `pollard/0.1`.
5. **Cross-revision continuity (`--previous`):** Supports `pollard/0.1 -> pollard/0.1`, `pollard/0.1 -> pollard/0.2`, and `pollard/0.2 -> pollard/0.2` (rejects `pollard/0.2 -> pollard/0.1` downgrades). Append-only `status_changes[]`, terminal-only objection removal, immutable claim statements, and immutable `claim_id`/`summary`/`author`/`check` on retained objections. Settled objections may be removed cleanly even when `counter[]` becomes empty in `pollard/0.2`. Disappearing `claims[].id` or `next_checks[].id` emit deterministic warnings.
6. **Separate reviewer vs. evidence-origin accounting:** Distinct reviewers, distinct model families, and distinct evidence origins (unified transitively across declared `origin_id` and `sha256`, counted over cited sources) are reported separately with zero composite numeric scoring.

## CLI Usage

```bash
python3 scripts/pollard_validate.py path/to/record.json \
  [--sources-root DIR] \
  [--brief-root DIR] \
  [--git-repos NAME=PATH]... \
  [--git-root DIR] \
  [--previous path/to/prev.json] \
  [--json]
```

Set `experiment.check_by` (strict `YYYY-MM-DD`) when recording a decision (`scripts/pollard_record.py init --check-by ...`, `record-decision --check-by ...`, or `revise --check-by ...`), and run `scripts/pollard_record.py due PATH... [--as-of YYYY-MM-DD] [--json]` weekly to list due and undated outcome checks.

## Graduation Bar for Parked Mechanisms

Multi-agent council and other heavier mechanisms remain parked outside `pollard/0.2` until they beat the single-investigator baseline on **>= 4 unseen cases** with independent readers, median human review time within **+10%**, and **no higher spend**.
