#!/usr/bin/env python3
"""Offline, deterministic, read-only validator for pollard/0.1 records.

Zero model calls, zero network access, zero filesystem writes, and zero numeric
convergence scoring. See docs/spec/contracts/pollard-0.1.md for the contract.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "pollard/0.1"

_UNSET = object()

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
SOURCE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
# Bound line numbers to 1..9 digits (<= 999,999,999) to prevent oversized int parsing.
POINTER_RE = re.compile(
    r"^([A-Za-z0-9][A-Za-z0-9._:-]{0,63})@L?([1-9][0-9]{0,8})(?:-L?([1-9][0-9]{0,8}))?$"
)
EXTERNAL_URI_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")
RFC3339_UTC_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|\+00:00)$"
)

VISIBILITY_VALUES = frozenset({"private", "internal", "public"})
CLAIM_KINDS = frozenset(
    {"fact", "inference", "recommendation_premise", "prediction", "risk"}
)
EVIDENCE_KINDS = frozenset(
    {
        "direct_observation",
        "reproduced_test",
        "primary_source",
        "secondary_source",
        "inference",
        "unverified",
    }
)
CONFIDENCE_VALUES = frozenset({"low", "medium", "high", "unknown"})
ADOPTION_STATUSES = frozenset({"adopted", "modified", "rejected"})
OUTCOME_STATUSES = frozenset({"helped", "neutral", "regressed", "inconclusive"})
TERMINAL_COUNTER_STATUSES = frozenset(
    {"addressed", "refuted", "superseded", "withdrawn"}
)
NON_TERMINAL_COUNTER_STATUSES = frozenset({"open", "deferred"})
COUNTER_STATUSES = TERMINAL_COUNTER_STATUSES | NON_TERMINAL_COUNTER_STATUSES

FORBIDDEN_KEYS = frozenset(
    {"consensus", "merged", "merged_from", "weighted_score", "numeric_score"}
)

TOP_LEVEL_REQUIRED = frozenset(
    {
        "schema_version",
        "id",
        "as_of",
        "owner",
        "visibility",
        "question",
        "sources",
        "claims",
        "recommendation",
        "decision",
        "experiment",
        "adoption",
        "outcome",
    }
)
TOP_LEVEL_ALLOWED = TOP_LEVEL_REQUIRED | frozenset(
    {"insight_ref", "positions", "status_changes"}
)
SOURCE_ALLOWED = frozenset(
    {"id", "uri", "version", "sha256", "assessment", "snapshot_path", "origin_id"}
)
CLAIM_ALLOWED = frozenset(
    {
        "id",
        "statement",
        "kind",
        "supports",
        "evidence_kind",
        "confidence",
        "counter",
        "limits",
        "reviewers",
    }
)
COUNTER_ALLOWED = frozenset(
    {"id", "summary", "status", "author", "model_family", "source_ref"}
)
POSITION_ALLOWED = frozenset(
    {"id", "author", "stance", "prediction", "test", "model_family"}
)
RECOMMENDATION_ALLOWED = frozenset({"id", "summary", "claim_ids"})
DECISION_ALLOWED = frozenset({"receipt_id", "decided_at", "status", "authority"})
EXPERIMENT_ALLOWED = frozenset({"prediction", "falsifier", "owner", "status"})
RECEIPT_STATE_ALLOWED = frozenset(
    {"status", "receipt_id", "observed_at", "evidence_ref"}
)
STATUS_CHANGE_ALLOWED = frozenset(
    {"objection_id", "from_status", "to_status", "reason", "changed_at"}
)


class StrictJSONError(ValueError):
    """Raised when JSON is invalid, has duplicate keys, NaN, or excessive depth."""


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for k, v in pairs:
        if k in obj:
            raise StrictJSONError(f"duplicate JSON object key: {k!r}")
        obj[k] = v
    return obj


def _reject_non_finite(token: str) -> Any:
    raise StrictJSONError(f"non-finite JSON numeric constant rejected: {token!r}")


def load_strict_json(path: Path) -> Any:
    """Read UTF-8 JSON fail-closed: rejects duplicate keys, NaN, huge ints, deep recursion."""
    raw = path.read_text(encoding="utf-8")
    try:
        return json.loads(
            raw,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_non_finite,
        )
    except StrictJSONError:
        raise
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        raise StrictJSONError(f"invalid JSON in {path}: {exc}") from exc


def _is_non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _str_in(value: Any, allowed: frozenset[str]) -> bool:
    return isinstance(value, str) and value in allowed


def _has_forbidden_path_chars(text: str) -> bool:
    return "\x00" in text or any(0xD800 <= ord(ch) <= 0xDFFF for ch in text)


def _parse_utc_rfc3339(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    if RFC3339_UTC_RE.fullmatch(value) is None:
        return None
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    # Python fromisoformat accepts up to 6 fractional digits reliably across 3.11+
    dot = normalized.find(".")
    if dot != -1:
        plus = normalized.find("+", dot)
        frac = normalized[dot + 1 : plus]
        if len(frac) > 6:
            normalized = normalized[: dot + 1] + frac[:6] + normalized[plus:]
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() != timezone.utc.utcoffset(parsed):
        return None
    return parsed


def _is_utc_iso8601(value: Any) -> bool:
    return _parse_utc_rfc3339(value) is not None


def _count_lines(text: str) -> int:
    """Count lines strictly by LF to match git, sed, and POSIX editors."""
    if not text:
        return 0
    return text.count("\n") + (0 if text.endswith("\n") else 1)


def _check_keys(
    obj: dict[str, Any],
    allowed: frozenset[str],
    path: str,
    errors: list[str],
) -> None:
    for key in sorted(obj.keys()):
        if key in FORBIDDEN_KEYS:
            errors.append(
                f"{path}.{key}: forbidden field {key!r} (no merged consensus or numeric scores)"
            )
        elif key not in allowed:
            errors.append(f"{path}.{key}: unknown field {key!r}")


def _parse_pointer(pointer: Any) -> tuple[str, int, int] | None:
    if not isinstance(pointer, str):
        return None
    m = POINTER_RE.fullmatch(pointer)
    if not m:
        return None
    source_id, start_s, end_s = m.group(1), m.group(2), m.group(3)
    start = int(start_s)
    end = int(end_s) if end_s is not None else start
    if start < 1 or end < start:
        return None
    return source_id, start, end


def _resolve_source_file(
    source: dict[str, Any],
    sources_root: Path,
    source_path_label: str,
    errors: list[str],
) -> tuple[bytes, int] | None:
    """Resolve and verify a pinned source strictly within sources_root."""
    rel_candidate = source.get("snapshot_path")
    if rel_candidate is None:
        uri = source.get("uri")
        if not _is_non_empty_str(uri):
            errors.append(f"{source_path_label}: missing or invalid uri for --sources-root")
            return None
        if EXTERNAL_URI_RE.match(uri):
            errors.append(
                f"{source_path_label}: external URI requires local snapshot_path under --sources-root"
            )
            return None
        rel_candidate = uri

    if not _is_non_empty_str(rel_candidate):
        errors.append(f"{source_path_label}: empty or non-string source file path")
        return None

    if _has_forbidden_path_chars(rel_candidate):
        errors.append(
            f"{source_path_label}: path contains NUL byte or invalid Unicode surrogate"
        )
        return None

    try:
        candidate_path = Path(rel_candidate)
        if candidate_path.is_absolute():
            errors.append(
                f"{source_path_label}: absolute path {rel_candidate!r} rejected under --sources-root"
            )
            return None

        root_resolved = sources_root.resolve(strict=True)
        joined = root_resolved / candidate_path
        resolved = joined.resolve(strict=True)
    except FileNotFoundError:
        errors.append(
            f"{source_path_label}: pinned source file not found: {rel_candidate!r}"
        )
        return None
    except (OSError, ValueError, RuntimeError, UnicodeError) as exc:
        errors.append(
            f"{source_path_label}: cannot resolve {rel_candidate!r}: {exc}"
        )
        return None

    if not resolved.is_relative_to(root_resolved):
        errors.append(
            f"{source_path_label}: path escapes --sources-root: {rel_candidate!r}"
        )
        return None

    try:
        if not resolved.is_file():
            errors.append(
                f"{source_path_label}: resolved path is not a regular file: {rel_candidate!r}"
            )
            return None
        raw_bytes = resolved.read_bytes()
    except (OSError, ValueError, RuntimeError) as exc:
        errors.append(
            f"{source_path_label}: cannot read {rel_candidate!r}: {exc}"
        )
        return None

    actual_sha = hashlib.sha256(raw_bytes).hexdigest()
    expected_sha = source.get("sha256")
    if actual_sha != expected_sha:
        errors.append(
            f"{source_path_label}: sha256 mismatch (expected {expected_sha}, got {actual_sha})"
        )
        return None

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        errors.append(f"{source_path_label}: source is not valid UTF-8: {exc}")
        return None

    return raw_bytes, _count_lines(text)


def _validate_receipt_state(
    value: Any,
    field_name: str,
    allowed_statuses: frozenset[str],
    errors: list[str],
) -> tuple[str | None, datetime | None]:
    """Validate 'UNKNOWN' or receipt object. Returns (status, observed_dt)."""
    if value == "UNKNOWN":
        return "UNKNOWN", None
    if not isinstance(value, dict):
        errors.append(
            f"{field_name}: must be 'UNKNOWN' or a receipt object (cannot leave UNKNOWN without receipt)"
        )
        return None, None
    _check_keys(value, RECEIPT_STATE_ALLOWED, field_name, errors)
    status = value.get("status")
    if not _str_in(status, allowed_statuses):
        errors.append(
            f"{field_name}.status: must be one of {sorted(allowed_statuses)}, got {status!r}"
        )
        status = None
    if not _is_non_empty_str(value.get("receipt_id")):
        errors.append(f"{field_name}.receipt_id: required non-empty string")
    obs_dt = _parse_utc_rfc3339(value.get("observed_at"))
    if obs_dt is None:
        errors.append(f"{field_name}.observed_at: required strict RFC 3339 UTC timestamp")
    if not _is_non_empty_str(value.get("evidence_ref")):
        errors.append(f"{field_name}.evidence_ref: required non-empty string")
    return status, obs_dt


def _extract_objection_details(record: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Return mapping of counter/objection id -> {status, summary, author, claim_id}."""
    out: dict[str, dict[str, Any]] = {}
    claims = record.get("claims")
    if not isinstance(claims, list):
        return out
    for claim in claims:
        if not isinstance(claim, dict):
            continue
        claim_id = claim.get("id")
        counters = claim.get("counter")
        if not isinstance(counters, list):
            continue
        for c in counters:
            if isinstance(c, dict) and _is_non_empty_str(c.get("id")):
                st = c.get("status") if _is_non_empty_str(c.get("status")) else "open"
                out[c["id"]] = {
                    "status": st,
                    "summary": c.get("summary"),
                    "author": c.get("author"),
                    "claim_id": claim_id,
                }
    return out


def _extract_claim_statements(record: dict[str, Any]) -> dict[str, Any]:
    """Return mapping of claim id -> statement."""
    out: dict[str, Any] = {}
    claims = record.get("claims")
    if not isinstance(claims, list):
        return out
    for claim in claims:
        if isinstance(claim, dict) and _is_non_empty_str(claim.get("id")):
            out[claim["id"]] = claim.get("statement")
    return out


def _extract_status_change_tuples(
    record: dict[str, Any],
) -> tuple[list[tuple[str, str, str, str, str]], set[str]]:
    """Return canonical tuples of prior status_changes and their objection_ids."""
    tuples: list[tuple[str, str, str, str, str]] = []
    ids: set[str] = set()
    changes = record.get("status_changes")
    if not isinstance(changes, list):
        return tuples, ids
    for ch in changes:
        if not isinstance(ch, dict):
            continue
        oid = ch.get("objection_id")
        if _is_non_empty_str(oid):
            ids.add(oid)
            tuples.append(
                (
                    oid,
                    str(ch.get("from_status", "")),
                    str(ch.get("to_status", "")),
                    str(ch.get("reason", "")),
                    str(ch.get("changed_at", "")),
                )
            )
    return tuples, ids


def _unify_evidence_origins(
    sources_by_id: dict[str, dict[str, Any]],
    referenced_source_ids: set[str],
) -> list[str]:
    """Count distinct evidence origins over cited sources after linking all declared sources."""
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            # Deterministic canonical root (lexicographically smaller)
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    # Link ALL declared sources first so bridging entries unify transitive equivalents (N-4).
    for sid in sorted(sources_by_id.keys()):
        src = sources_by_id[sid]
        sha = src.get("sha256")
        oid = src.get("origin_id")
        sha_key = f"sha256:{sha}" if _is_non_empty_str(sha) else None
        oid_key = f"origin:{oid.strip()}" if _is_non_empty_str(oid) else None
        if sha_key and oid_key:
            union(sha_key, oid_key)
        elif sha_key:
            find(sha_key)
        elif oid_key:
            find(oid_key)

    # Count distinct unified roots ONLY over actually referenced sources.
    nodes: list[str] = []
    for sid in sorted(referenced_source_ids):
        src = sources_by_id.get(sid)
        if not src:
            continue
        sha = src.get("sha256")
        oid = src.get("origin_id")
        if _is_non_empty_str(sha):
            nodes.append(f"sha256:{sha}")
        elif _is_non_empty_str(oid):
            nodes.append(f"origin:{oid.strip()}")

    return sorted({find(n) for n in nodes})


def _walk_status_chain(
    start_status: str,
    entries: list[tuple[datetime, int, dict[str, Any]]],
) -> tuple[bool, str, str | None]:
    """Walk ordered status_changes starting from start_status.

    Returns (ok, final_status, error_detail).
    """
    ordered = sorted(entries, key=lambda item: (item[0], item[1]))
    state = start_status
    for _, _, ch in ordered:
        frm = ch.get("from_status")
        to = ch.get("to_status")
        reason = ch.get("reason")
        if frm != state:
            return (
                False,
                state,
                f"expected from_status={state!r}, got {frm!r}->{to!r}",
            )
        if not _str_in(to, COUNTER_STATUSES) or to == state:
            return (
                False,
                state,
                f"invalid or no-op transition {frm!r}->{to!r}",
            )
        if not _is_non_empty_str(reason):
            return False, state, "empty reason in status_changes"
        state = to
    return True, state, None


def validate_record(
    record: Any,
    *,
    sources_root: Path | None = None,
    previous: Any = _UNSET,
) -> dict[str, Any]:
    """Validate a pollard/0.1 record deterministically and read-only.

    Returns a JSON-serializable report with keys:
      ok, schema_version, sources_verified, errors, warnings, accounting
    """
    errors: list[str] = []
    warnings: list[str] = []

    if not isinstance(record, dict):
        return {
            "ok": False,
            "schema_version": SCHEMA_VERSION,
            "sources_verified": False,
            "errors": ["root: record must be a JSON object"],
            "warnings": [],
            "accounting": {},
        }

    _check_keys(record, TOP_LEVEL_ALLOWED, "root", errors)
    for req in sorted(TOP_LEVEL_REQUIRED):
        if req not in record:
            errors.append(f"root.{req}: missing required field")

    # 1. Core scalar metadata
    if record.get("schema_version") != SCHEMA_VERSION:
        errors.append(
            f"root.schema_version: expected {SCHEMA_VERSION!r}, got {record.get('schema_version')!r}"
        )
    if not (isinstance(record.get("id"), str) and ID_RE.fullmatch(record["id"])):
        errors.append("root.id: must match ^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
    curr_as_of = _parse_utc_rfc3339(record.get("as_of"))
    if curr_as_of is None:
        errors.append("root.as_of: must be a strict RFC 3339 UTC timestamp")

    owner = record.get("owner")
    if not _is_non_empty_str(owner):
        errors.append("root.owner: required non-empty role string")
    elif "@" in owner:
        errors.append(
            f"root.owner: must name a role, not a personal email or @handle ({owner!r})"
        )

    if not _str_in(record.get("visibility"), VISIBILITY_VALUES):
        errors.append(
            f"root.visibility: must be one of {sorted(VISIBILITY_VALUES)}"
        )
    if not _is_non_empty_str(record.get("question")):
        errors.append("root.question: required non-empty string")

    if "insight_ref" in record and record["insight_ref"] is not None:
        if not _is_non_empty_str(record["insight_ref"]):
            errors.append("root.insight_ref: must be null or a non-empty string")

    # 2. Sources
    sources_by_id: dict[str, dict[str, Any]] = {}
    origin_by_sha: dict[str, str] = {}
    sources_raw = record.get("sources")
    if not isinstance(sources_raw, list) or len(sources_raw) == 0:
        errors.append("root.sources: must be a non-empty array")
    else:
        for idx, src in enumerate(sources_raw):
            sp = f"sources[{idx}]"
            if not isinstance(src, dict):
                errors.append(f"{sp}: must be an object")
                continue
            _check_keys(src, SOURCE_ALLOWED, sp, errors)
            sid = src.get("id")
            if not (isinstance(sid, str) and SOURCE_ID_RE.fullmatch(sid)):
                errors.append(f"{sp}.id: invalid source id {sid!r}")
            elif sid in sources_by_id:
                errors.append(f"{sp}.id: duplicate source id {sid!r}")
            else:
                sources_by_id[sid] = src

            if not _is_non_empty_str(src.get("uri")):
                errors.append(f"{sp}.uri: required non-empty string")
            if not _is_non_empty_str(src.get("version")):
                errors.append(f"{sp}.version: required non-empty string")
            sha = src.get("sha256")
            valid_sha = isinstance(sha, str) and SHA256_RE.fullmatch(sha) is not None
            if not valid_sha:
                errors.append(
                    f"{sp}.sha256: must be 64 lowercase hex characters"
                )
            if not _is_non_empty_str(src.get("assessment")):
                errors.append(f"{sp}.assessment: required non-empty string")
            if "snapshot_path" in src and src["snapshot_path"] is not None:
                if not _is_non_empty_str(src["snapshot_path"]):
                    errors.append(
                        f"{sp}.snapshot_path: must be a non-empty string when set"
                    )
            if "origin_id" in src and src["origin_id"] is not None:
                if not _is_non_empty_str(src["origin_id"]):
                    errors.append(
                        f"{sp}.origin_id: must be a non-empty string when set"
                    )
                elif valid_sha:
                    oid_norm = src["origin_id"].strip()
                    prev_oid = origin_by_sha.get(sha)
                    if prev_oid is not None and prev_oid != oid_norm:
                        errors.append(
                            f"{sp}.origin_id: conflicting origin_id {oid_norm!r} vs {prev_oid!r} for identical sha256 {sha}"
                        )
                    else:
                        origin_by_sha[sha] = oid_norm

    # Verify all declared sources up front when --sources-root is supplied so
    # unreferenced sources cannot smuggle broken hashes or path escapes.
    verified_line_counts: dict[str, int | None] = {}
    sources_verified = False
    if sources_root is None:
        warnings.append(
            "sources_verified=false: --sources-root omitted; pinned source hashes and line bounds were not verified against disk"
        )
    else:
        source_errors_before = len(errors)
        for sid, src in sources_by_id.items():
            resolved = _resolve_source_file(
                src,
                sources_root,
                f"sources[{sid}]",
                errors,
            )
            verified_line_counts[sid] = resolved[1] if resolved is not None else None
        sources_verified = bool(sources_by_id) and (len(errors) == source_errors_before)

    def verify_pointer(ptr: Any, ptr_label: str) -> str | None:
        parsed = _parse_pointer(ptr)
        if parsed is None:
            errors.append(
                f"{ptr_label}: invalid pointer {ptr!r} (expected '<source_id>@L<start>[-L<end>]')"
            )
            return None
        sid, start, end = parsed
        if sid not in sources_by_id:
            errors.append(
                f"{ptr_label}: source_id {sid!r} not declared in sources[]"
            )
            return None
        if sources_root is not None:
            total_lines = verified_line_counts.get(sid)
            if total_lines is not None and end > total_lines:
                errors.append(
                    f"{ptr_label}: line range {start}-{end} exceeds {sid} line count ({total_lines})"
                )
        return sid

    # 3. Claims & counters
    claims_by_id: dict[str, dict[str, Any]] = {}
    counter_details: dict[str, dict[str, Any]] = {}
    referenced_source_ids: set[str] = set()
    reviewers: set[str] = set()
    model_families: set[str] = set()

    claims_raw = record.get("claims")
    if not isinstance(claims_raw, list) or len(claims_raw) == 0:
        errors.append("root.claims: must be a non-empty array")
    else:
        for idx, claim in enumerate(claims_raw):
            cp = f"claims[{idx}]"
            if not isinstance(claim, dict):
                errors.append(f"{cp}: must be an object")
                continue
            _check_keys(claim, CLAIM_ALLOWED, cp, errors)

            cid = claim.get("id")
            if not (isinstance(cid, str) and ID_RE.fullmatch(cid)):
                errors.append(f"{cp}.id: invalid claim id {cid!r}")
            elif cid in claims_by_id:
                errors.append(f"{cp}.id: duplicate claim id {cid!r}")
            else:
                claims_by_id[cid] = claim

            if not _is_non_empty_str(claim.get("statement")):
                errors.append(f"{cp}.statement: required non-empty string")
            if not _str_in(claim.get("kind"), CLAIM_KINDS):
                errors.append(
                    f"{cp}.kind: must be one of {sorted(CLAIM_KINDS)}"
                )
            if not _str_in(claim.get("evidence_kind"), EVIDENCE_KINDS):
                errors.append(
                    f"{cp}.evidence_kind: must be one of {sorted(EVIDENCE_KINDS)}"
                )
            if not _str_in(claim.get("confidence"), CONFIDENCE_VALUES):
                errors.append(
                    f"{cp}.confidence: must be one of {sorted(CONFIDENCE_VALUES)}"
                )

            supports = claim.get("supports")
            if not isinstance(supports, list) or len(supports) == 0:
                errors.append(f"{cp}.supports: must be a non-empty array")
            else:
                for s_idx, ptr in enumerate(supports):
                    sid = verify_pointer(ptr, f"{cp}.supports[{s_idx}]")
                    if sid is not None:
                        referenced_source_ids.add(sid)

            counters = claim.get("counter")
            if not isinstance(counters, list) or len(counters) == 0:
                errors.append(
                    f"{cp}.counter: every claim requires at least one counter/objection"
                )
            else:
                for k_idx, ctr in enumerate(counters):
                    kp = f"{cp}.counter[{k_idx}]"
                    if not isinstance(ctr, dict):
                        errors.append(f"{kp}: must be an object")
                        continue
                    _check_keys(ctr, COUNTER_ALLOWED, kp, errors)
                    kid = ctr.get("id")
                    if not (isinstance(kid, str) and ID_RE.fullmatch(kid)):
                        errors.append(f"{kp}.id: invalid counter id {kid!r}")
                    elif kid in counter_details:
                        errors.append(f"{kp}.id: duplicate counter id {kid!r}")
                    else:
                        status_val = ctr.get("status", "open")
                        if not _str_in(status_val, COUNTER_STATUSES):
                            errors.append(
                                f"{kp}.status: must be one of {sorted(COUNTER_STATUSES)}"
                            )
                            status_val = "open"
                        counter_details[kid] = {
                            "status": status_val,
                            "summary": ctr.get("summary"),
                            "author": ctr.get("author"),
                            "claim_id": cid,
                        }
                    if not _is_non_empty_str(ctr.get("summary")):
                        errors.append(f"{kp}.summary: required non-empty string")
                    if "author" in ctr and ctr["author"] is not None:
                        if not _is_non_empty_str(ctr["author"]):
                            errors.append(f"{kp}.author: must be non-empty string")
                        else:
                            reviewers.add(ctr["author"].strip())
                    if "model_family" in ctr and ctr["model_family"] is not None:
                        if not _is_non_empty_str(ctr["model_family"]):
                            errors.append(
                                f"{kp}.model_family: must be non-empty string"
                            )
                        elif ctr["model_family"].strip().lower() != "unknown":
                            model_families.add(ctr["model_family"].strip().lower())
                    if "source_ref" in ctr and ctr["source_ref"] is not None:
                        verify_pointer(ctr["source_ref"], f"{kp}.source_ref")

            limits = claim.get("limits")
            if not isinstance(limits, list):
                errors.append(f"{cp}.limits: required array of qualification strings")
            else:
                if len(limits) == 0:
                    warnings.append(
                        f"{cp}.limits: empty qualification list; attach scope caveats if any apply"
                    )
                for l_idx, lim in enumerate(limits):
                    if not _is_non_empty_str(lim):
                        errors.append(
                            f"{cp}.limits[{l_idx}]: must be a non-empty string"
                        )

            if "reviewers" in claim and claim["reviewers"] is not None:
                if not isinstance(claim["reviewers"], list):
                    errors.append(f"{cp}.reviewers: must be an array of strings")
                else:
                    for r_idx, rev in enumerate(claim["reviewers"]):
                        if not _is_non_empty_str(rev):
                            errors.append(
                                f"{cp}.reviewers[{r_idx}]: must be non-empty string"
                            )
                        else:
                            reviewers.add(rev.strip())

    # 4. Optional positions (never merged, no consensus)
    positions_count = 0
    if "positions" in record and record["positions"] is not None:
        positions = record["positions"]
        if not isinstance(positions, list):
            errors.append("root.positions: must be an array")
        else:
            pos_ids: set[str] = set()
            for idx, pos in enumerate(positions):
                pp = f"positions[{idx}]"
                if not isinstance(pos, dict):
                    errors.append(f"{pp}: must be an object")
                    continue
                _check_keys(pos, POSITION_ALLOWED, pp, errors)
                pid = pos.get("id")
                if not (isinstance(pid, str) and ID_RE.fullmatch(pid)):
                    errors.append(f"{pp}.id: invalid position id {pid!r}")
                elif pid in pos_ids:
                    errors.append(f"{pp}.id: duplicate position id {pid!r}")
                else:
                    pos_ids.add(pid)
                for fld in ("author", "stance", "prediction", "test"):
                    if not _is_non_empty_str(pos.get(fld)):
                        errors.append(f"{pp}.{fld}: required non-empty string")
                if _is_non_empty_str(pos.get("author")):
                    reviewers.add(pos["author"].strip())
                if "model_family" in pos and pos["model_family"] is not None:
                    if not _is_non_empty_str(pos["model_family"]):
                        errors.append(f"{pp}.model_family: must be non-empty string")
                    elif pos["model_family"].strip().lower() != "unknown":
                        model_families.add(pos["model_family"].strip().lower())
                positions_count += 1

    # 5. Recommendation, decision, experiment
    rec = record.get("recommendation")
    if not isinstance(rec, dict):
        errors.append("root.recommendation: must be an object")
    else:
        _check_keys(rec, RECOMMENDATION_ALLOWED, "recommendation", errors)
        if not (isinstance(rec.get("id"), str) and ID_RE.fullmatch(rec["id"])):
            errors.append("recommendation.id: invalid recommendation id")
        if not _is_non_empty_str(rec.get("summary")):
            errors.append("recommendation.summary: required non-empty string")
        cids = rec.get("claim_ids")
        if not isinstance(cids, list) or len(cids) == 0:
            errors.append(
                "recommendation.claim_ids: must reference at least one claim"
            )
        else:
            for c_idx, cid in enumerate(cids):
                if not isinstance(cid, str) or cid not in claims_by_id:
                    errors.append(
                        f"recommendation.claim_ids[{c_idx}]: unknown claim id {cid!r}"
                    )

    dec = record.get("decision")
    if dec is not None:
        if not isinstance(dec, dict):
            errors.append("root.decision: must be null or a decision receipt object")
        else:
            _check_keys(dec, DECISION_ALLOWED, "decision", errors)
            for fld in ("receipt_id", "status", "authority"):
                if not _is_non_empty_str(dec.get(fld)):
                    errors.append(f"decision.{fld}: required non-empty string")
            dec_dt = _parse_utc_rfc3339(dec.get("decided_at"))
            if dec_dt is None:
                errors.append("decision.decided_at: required strict RFC 3339 UTC timestamp")
            elif curr_as_of is not None and dec_dt > curr_as_of:
                errors.append(
                    f"decision.decided_at: cannot postdate record as_of ({record.get('as_of')!r})"
                )

    exp = record.get("experiment")
    if not isinstance(exp, dict):
        errors.append(
            "root.experiment: required object with prediction and falsifier"
        )
    else:
        _check_keys(exp, EXPERIMENT_ALLOWED, "experiment", errors)
        if not _is_non_empty_str(exp.get("prediction")):
            errors.append("experiment.prediction: required non-empty string")
        if not _is_non_empty_str(exp.get("falsifier")):
            errors.append(
                "experiment.falsifier: every recommendation requires a non-empty falsifier"
            )
        if "owner" in exp and exp["owner"] is not None:
            if not _is_non_empty_str(exp["owner"]):
                errors.append("experiment.owner: must be non-empty string")
            elif "@" in exp["owner"]:
                errors.append(
                    f"experiment.owner: must name a role, not a personal email or @handle ({exp['owner']!r})"
                )
        if "status" in exp and exp["status"] is not None:
            if not _is_non_empty_str(exp["status"]):
                errors.append("experiment.status: must be non-empty string")

    # 6. Receipt-locked adoption & outcome (+ causal ordering / consistency)
    adopt_status, adopt_dt = _validate_receipt_state(
        record.get("adoption"), "adoption", ADOPTION_STATUSES, errors
    )
    out_status, out_dt = _validate_receipt_state(
        record.get("outcome"), "outcome", OUTCOME_STATUSES, errors
    )
    if record.get("adoption") == "UNKNOWN" and record.get("outcome") not in ("UNKNOWN", None):
        errors.append(
            "outcome: cannot record observed outcome while adoption is still 'UNKNOWN'"
        )
    if adopt_status == "rejected" and out_status == "helped":
        errors.append(
            "outcome: cannot claim outcome 'helped' when adoption status is 'rejected'"
        )
    if adopt_dt is not None and curr_as_of is not None and adopt_dt > curr_as_of:
        errors.append(
            f"adoption.observed_at: cannot postdate record as_of ({record.get('as_of')!r})"
        )
    if out_dt is not None and curr_as_of is not None and out_dt > curr_as_of:
        errors.append(
            f"outcome.observed_at: cannot postdate record as_of ({record.get('as_of')!r})"
        )
    if adopt_dt is not None and out_dt is not None and out_dt < adopt_dt:
        errors.append(
            "outcome.observed_at: cannot predate adoption.observed_at"
        )

    # 7. Status changes & cross-version objection continuity
    status_changes_by_obj: dict[str, list[tuple[datetime, int, dict[str, Any]]]] = {}
    if "status_changes" in record and record["status_changes"] is not None:
        changes = record["status_changes"]
        if not isinstance(changes, list):
            errors.append("root.status_changes: must be an array")
        else:
            for idx, ch in enumerate(changes):
                chp = f"status_changes[{idx}]"
                if not isinstance(ch, dict):
                    errors.append(f"{chp}: must be an object")
                    continue
                _check_keys(ch, STATUS_CHANGE_ALLOWED, chp, errors)
                oid = ch.get("objection_id")
                if not (isinstance(oid, str) and ID_RE.fullmatch(oid)):
                    errors.append(f"{chp}.objection_id: invalid objection_id {oid!r}")
                    oid = None
                if not _str_in(ch.get("from_status"), COUNTER_STATUSES):
                    errors.append(
                        f"{chp}.from_status: must be one of {sorted(COUNTER_STATUSES)}"
                    )
                if not _str_in(ch.get("to_status"), COUNTER_STATUSES):
                    errors.append(
                        f"{chp}.to_status: must be one of {sorted(COUNTER_STATUSES)}"
                    )
                if not _is_non_empty_str(ch.get("reason")):
                    errors.append(f"{chp}.reason: required non-empty string")
                ch_dt = _parse_utc_rfc3339(ch.get("changed_at"))
                if ch_dt is None:
                    errors.append(
                        f"{chp}.changed_at: required strict RFC 3339 UTC timestamp"
                    )
                elif curr_as_of is not None and ch_dt > curr_as_of:
                    errors.append(
                        f"{chp}.changed_at: cannot postdate record as_of ({record.get('as_of')!r})"
                    )
                if oid is not None and ch_dt is not None:
                    status_changes_by_obj.setdefault(oid, []).append((ch_dt, idx, ch))

    if previous is not _UNSET:
        if not isinstance(previous, dict):
            errors.append("previous: previous record must be a JSON object")
        else:
            prev_check = validate_record(previous)
            if not prev_check["ok"]:
                errors.append(
                    f"previous: invalid baseline record ({len(prev_check['errors'])} errors)"
                )
            if (
                isinstance(record.get("id"), str)
                and isinstance(previous.get("id"), str)
                and record["id"] != previous["id"]
            ):
                errors.append(
                    f"previous: record id mismatch ({record['id']!r} != {previous['id']!r})"
                )
            prev_as_of = _parse_utc_rfc3339(previous.get("as_of"))
            if curr_as_of is not None and prev_as_of is not None:
                if curr_as_of <= prev_as_of:
                    errors.append(
                        f"previous: record as_of ({record.get('as_of')!r}) must strictly advance past previous as_of ({previous.get('as_of')!r})"
                    )

            prev_objections = _extract_objection_details(previous)
            prev_claims = _extract_claim_statements(previous)
            prev_sc_tuples, prev_history_ids = _extract_status_change_tuples(previous)
            curr_sc_tuples, _ = _extract_status_change_tuples(record)

            # Enforce append-only status_changes history across revisions (N-1).
            curr_sc_counts: dict[tuple[str, str, str, str, str], int] = {}
            for tup in curr_sc_tuples:
                curr_sc_counts[tup] = curr_sc_counts.get(tup, 0) + 1
            prev_sc_counts: dict[tuple[str, str, str, str, str], int] = {}
            for tup in prev_sc_tuples:
                prev_sc_counts[tup] = prev_sc_counts.get(tup, 0) + 1
            for tup, need in sorted(prev_sc_counts.items()):
                if curr_sc_counts.get(tup, 0) < need:
                    errors.append(
                        f"continuity: prior status_changes entry for {tup[0]!r} ({tup[1]}->{tup[2]} at {tup[4]}) was erased or modified"
                    )

            # Retained claims must keep immutable statements under the same ID (N-6).
            for cid, prev_stmt in sorted(prev_claims.items()):
                if cid in claims_by_id and claims_by_id[cid].get("statement") != prev_stmt:
                    errors.append(
                        f"continuity: claim {cid!r} statement mutated under the same id"
                    )

            known_ids = (
                set(prev_objections.keys())
                | set(counter_details.keys())
                | prev_history_ids
            )
            for oid in sorted(status_changes_by_obj.keys()):
                if oid not in known_ids:
                    errors.append(
                        f"status_changes: unknown objection_id {oid!r} not present in previous, previous history, or current revision"
                    )
                elif oid not in prev_objections and oid not in counter_details and prev_as_of is not None:
                    # Historical-only ID from previous.status_changes cannot accept brand-new transitions.
                    for ch_dt, _, _ in status_changes_by_obj[oid]:
                        if ch_dt > prev_as_of:
                            errors.append(
                                f"continuity: cannot append new status_changes transition for already-removed historical objection {oid!r}"
                            )

            for oid, prev_info in sorted(prev_objections.items()):
                prev_status = prev_info["status"]
                all_entries = status_changes_by_obj.get(oid, [])
                if prev_as_of is not None and curr_as_of is not None:
                    window_entries = [
                        e for e in all_entries if prev_as_of < e[0] <= curr_as_of
                    ]
                else:
                    window_entries = list(all_entries)

                if oid not in counter_details:
                    if not window_entries:
                        # Settled terminal objections may be dropped in a later revision (N-3).
                        if prev_status not in TERMINAL_COUNTER_STATUSES:
                            errors.append(
                                f"continuity: objection {oid!r} disappeared without a status_changes entry dated in (previous.as_of, as_of]"
                            )
                    else:
                        ok_chain, final_st, detail = _walk_status_chain(
                            prev_status, window_entries
                        )
                        if not ok_chain:
                            errors.append(
                                f"continuity: objection {oid!r} removal has invalid status_changes chain ({detail})"
                            )
                        elif final_st not in TERMINAL_COUNTER_STATUSES:
                            errors.append(
                                f"continuity: objection {oid!r} cannot be removed with non-terminal status {final_st!r} (must reach one of {sorted(TERMINAL_COUNTER_STATUSES)})"
                            )
                else:
                    curr_info = counter_details[oid]
                    curr_status = curr_info["status"]
                    if curr_info.get("claim_id") != prev_info.get("claim_id"):
                        errors.append(
                            f"continuity: objection {oid!r} moved from claim {prev_info.get('claim_id')!r} to {curr_info.get('claim_id')!r}"
                        )
                    if curr_info.get("summary") != prev_info.get("summary"):
                        errors.append(
                            f"continuity: objection {oid!r} summary mutated under the same id (supersede with a new id instead)"
                        )
                    if curr_info.get("author") != prev_info.get("author"):
                        errors.append(
                            f"continuity: objection {oid!r} author mutated under the same id (supersede with a new id instead)"
                        )
                    if curr_status != prev_status:
                        if not window_entries:
                            errors.append(
                                f"continuity: objection {oid!r} changed status {prev_status!r} -> {curr_status!r} without a status_changes entry dated in (previous.as_of, as_of]"
                            )
                        else:
                            ok_chain, final_st, detail = _walk_status_chain(
                                prev_status, window_entries
                            )
                            if not ok_chain:
                                errors.append(
                                    f"continuity: objection {oid!r} has invalid status_changes chain ({detail})"
                                )
                            elif final_st != curr_status:
                                errors.append(
                                    f"continuity: objection {oid!r} status_changes chain ends at {final_st!r}, contradicting recorded status {curr_status!r}"
                                )
                    elif window_entries:
                        ok_chain, final_st, detail = _walk_status_chain(
                            prev_status, window_entries
                        )
                        if not ok_chain or final_st != curr_status:
                            errors.append(
                                f"continuity: status_changes for {oid!r} contradicts recorded status {curr_status!r}"
                            )

            # Check consistency of status_changes on brand-new objections added in this revision (N-2).
            for oid, curr_info in sorted(counter_details.items()):
                if oid in prev_objections:
                    continue
                new_entries = status_changes_by_obj.get(oid, [])
                if not new_entries:
                    continue
                ordered = sorted(new_entries, key=lambda item: (item[0], item[1]))
                if prev_as_of is not None:
                    for ch_dt, _, _ in ordered:
                        if ch_dt <= prev_as_of:
                            errors.append(
                                f"continuity: new objection {oid!r} has status_changes entry predating previous.as_of"
                            )
                first_from = ordered[0][2].get("from_status")
                if _str_in(first_from, COUNTER_STATUSES):
                    ok_chain, final_st, detail = _walk_status_chain(first_from, ordered)
                    if not ok_chain:
                        errors.append(
                            f"continuity: new objection {oid!r} has invalid status_changes chain ({detail})"
                        )
                    elif final_st != curr_info["status"]:
                        errors.append(
                            f"continuity: status_changes for new objection {oid!r} ends at {final_st!r}, contradicting recorded status {curr_info['status']!r}"
                        )
    else:
        # Standalone status_changes sanity checks when --previous is not supplied
        for oid, entries in sorted(status_changes_by_obj.items()):
            ordered = sorted(entries, key=lambda item: (item[0], item[1]))
            last_to = ordered[-1][2].get("to_status")
            if oid in counter_details:
                curr_st = counter_details[oid]["status"]
                if _str_in(last_to, COUNTER_STATUSES) and last_to != curr_st:
                    errors.append(
                        f"status_changes: latest transition for {oid!r} ends at {last_to!r}, contradicting recorded status {curr_st!r}"
                    )
            elif not _str_in(last_to, TERMINAL_COUNTER_STATUSES):
                errors.append(
                    f"status_changes: unknown objection_id {oid!r} is absent from claims[].counter[] and does not end in a terminal status"
                )

    # 8. Corroboration accounting (distinct reviewers vs distinct evidence origins; no numeric score)
    evidence_origins = _unify_evidence_origins(sources_by_id, referenced_source_ids)

    accounting = {
        "claim_count": len(claims_by_id),
        "source_count": len(sources_by_id),
        "referenced_source_count": len(referenced_source_ids),
        "counter_count": len(counter_details),
        "position_count": positions_count,
        "distinct_reviewers": len(reviewers),
        "reviewers": sorted(reviewers),
        "distinct_model_families": len(model_families),
        "model_families": sorted(model_families),
        "distinct_evidence_origins": len(evidence_origins),
        "evidence_origins": evidence_origins,
    }

    return {
        "ok": len(errors) == 0,
        "schema_version": SCHEMA_VERSION,
        "sources_verified": sources_verified,
        "errors": errors,
        "warnings": warnings,
        "accounting": accounting,
    }


def _emit_error(msg: str, *, as_json: bool) -> int:
    if as_json:
        print(
            json.dumps(
                {
                    "ok": False,
                    "schema_version": SCHEMA_VERSION,
                    "sources_verified": False,
                    "errors": [msg],
                    "warnings": [],
                    "accounting": {},
                },
                sort_keys=True,
            )
        )
    else:
        print(f"ERROR: {msg}", file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Offline deterministic read-only validator for pollard/0.1 records."
    )
    parser.add_argument("record", type=Path, help="Path to pollard/0.1 JSON record")
    parser.add_argument(
        "--sources-root",
        type=Path,
        default=None,
        help="Optional root directory containing pinned source snapshots",
    )
    parser.add_argument(
        "--previous",
        type=Path,
        default=None,
        help="Optional previous pollard/0.1 JSON revision for objection-continuity checks",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON report to stdout",
    )
    args = parser.parse_args(argv)

    try:
        record = load_strict_json(args.record)
    except (OSError, UnicodeError, StrictJSONError, ValueError, RuntimeError) as exc:
        return _emit_error(str(exc), as_json=args.json)

    previous: Any = _UNSET
    if args.previous is not None:
        try:
            previous = load_strict_json(args.previous)
        except (OSError, UnicodeError, StrictJSONError, ValueError, RuntimeError) as exc:
            return _emit_error(f"previous: {exc}", as_json=args.json)

    if args.sources_root is not None:
        try:
            is_dir = args.sources_root.is_dir()
        except (OSError, ValueError) as exc:
            return _emit_error(f"--sources-root invalid: {exc}", as_json=args.json)
        if not is_dir:
            return _emit_error(
                f"--sources-root is not an existing directory: {args.sources_root}",
                as_json=args.json,
            )

    report = validate_record(
        record, sources_root=args.sources_root, previous=previous
    )
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        status = "PASS" if report["ok"] else "FAIL"
        acc = report["accounting"]
        ver_note = "" if report["sources_verified"] else ", sources_verified=false"
        print(
            f"pollard/0.1 validation: {status} "
            f"(claims={acc.get('claim_count', 0)}, "
            f"distinct_reviewers={acc.get('distinct_reviewers', 0)}, "
            f"distinct_evidence_origins={acc.get('distinct_evidence_origins', 0)}{ver_note})"
        )
        for w in report["warnings"]:
            print(f"  WARN: {w}", file=sys.stderr)
        for e in report["errors"]:
            print(f"  ERR:  {e}", file=sys.stderr)

    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
