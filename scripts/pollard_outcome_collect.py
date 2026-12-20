#!/usr/bin/env python3
"""Offline, deterministic, read-only telemetry-to-outcome collector for Pollard.

Implements docs/spec/contracts/pollard-skaffen-feedback-0.1.md (`pollard-skaffen-feedback/0.1`):
  - Read-only bounded (<= 16 MiB) input adapters with O_NONBLOCK + O_NOFOLLOW + S_ISREG guards:
      * `metrics-json`: generic JSON snapshot (counts or rates) or pre-minted feedback summary
      * `feedback-summary`: strict validation of an existing pollard-skaffen-feedback/0.1 payload
      * `shadow-jsonl`: Clavain Track B5 / routing shadow JSONL split by --split-at or two files
      * `sqlite-events`: strict read-only immutable SQLite URI (mode=ro&immutable=1, zero WAL/SHM)
  - Exact Section 4 & Section 7 canonical `payload_sha256` computation and verification.
  - Strict two-stage evaluation:
      * Section 5.1 Hard Payload Rejection -> exit 1, structured JSON, NO outcome receipt, NO writes
      * Section 5.2 Statistical Sufficiency -> `"inconclusive"` when underpowered; else
        `"helped"`, `"neutral"`, or `"regressed"` per `polarity` and `delta = observed_rate - baseline_rate`
  - Optional closed-loop pipe into `scripts/pollard_record.py record-outcome` verified by
    `scripts/pollard_validate.py --previous`.

Zero external dependencies (Python stdlib + sibling pollard_validate), zero network calls,
zero model invocations, and zero mutations of source telemetry inputs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unicodedata
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
VALIDATOR_SCRIPT = SCRIPTS_DIR / "pollard_validate.py"
RECORD_SCRIPT = SCRIPTS_DIR / "pollard_record.py"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import pollard_validate as pv  # noqa: E402

FEEDBACK_SCHEMA_VERSION = "pollard-skaffen-feedback/0.1"
METRICS_SNAPSHOT_VERSIONS = frozenset({"metrics-snapshot/0.1", "pollard-metrics/0.1"})

MAX_INPUT_BYTES = pv.MAX_SOURCE_FILE_BYTES  # 16 MiB (16,777,216 bytes)
MAX_SQLITE_ROWS = 500_000
MAX_JSONL_LINES = 500_000
MAX_EMITTED_ERRORS = 50
SUBPROCESS_TIMEOUT_SECS = 30

DELTA_TOLERANCE = 1e-9
RATE_COUNT_TOLERANCE = 1e-6
COVERAGE_MISSING_SUM_MAX = 1.000001
MIN_VALID_YEAR = 2000
MAX_VALID_YEAR = 2100
MAX_WINDOW_DAYS = 3650.0
MAX_COUNT_INT = 10**15
MAX_FUTURE_CLOCK_SKEW_SECS = 300

SPEC_MIN_SAMPLES_FLOOR = 10
DEFAULT_MIN_SAMPLES = 10
SPEC_MIN_COVERAGE_FLOOR = 0.80
DEFAULT_MIN_COVERAGE = 0.80
SPEC_MAX_MISSING_CEILING = 0.20
DEFAULT_MAX_MISSING = 0.20
DEFAULT_MIN_WINDOW_DAYS = 7.0
DEFAULT_MIN_EFFECT = 0.01

POLARITIES = frozenset({"lower_is_better", "higher_is_better"})
SOURCE_KINDS = frozenset({"metrics-json", "shadow-jsonl", "sqlite-events", "feedback-summary"})
SQL_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
SQLITE_MAGIC_HEADER = b"SQLite format 3\x00"

FEEDBACK_REQUIRED_KEYS = frozenset(
    {
        "schema_version",
        "summary_id",
        "payload_sha256",
        "approved_by",
        "generated_at",
        "alephspect_window",
        "model_family",
        "task_class",
        "cohort_size",
        "coverage_rate",
        "missing_data_rate",
        "selection_bias_notes",
        "defect_escape_delta",
    }
)
FEEDBACK_OPTIONAL_KEYS = frozenset({"pollard_record_id", "insight_ref"})
FEEDBACK_ALLOWED_KEYS = FEEDBACK_REQUIRED_KEYS | FEEDBACK_OPTIONAL_KEYS
WINDOW_ALLOWED_KEYS = frozenset({"window_id", "start_utc", "end_utc"})
DELTA_ALLOWED_KEYS = frozenset(
    {"metric_name", "polarity", "baseline_rate", "observed_rate", "delta"}
)

METRICS_JSON_ALLOWED_KEYS = frozenset(
    {
        "schema_version",
        "summary_id",
        "approved_by",
        "generated_at",
        "observed_at",
        "alephspect_window",
        "window_id",
        "start_utc",
        "end_utc",
        "window_days",
        "model_family",
        "task_class",
        "cohort_size",
        "sample_size",
        "expected_sessions",
        "observed_sessions",
        "missing_sessions",
        "coverage_rate",
        "missing_data_rate",
        "missing_count",
        "selection_bias_notes",
        "metric_name",
        "polarity",
        "baseline_count",
        "baseline_events",
        "baseline_total",
        "observed_count",
        "observed_events",
        "observed_total",
        "baseline_rate",
        "observed_rate",
        "delta",
        "pollard_record_id",
        "insight_ref",
    }
)

# Section 3 / Section 5.1 hard raw-trace exclusion list (case-insensitive key match).
FORBIDDEN_RAW_FIELDS = frozenset(
    {
        "raw_prompts",
        "raw_prompt",
        "raw_trajectory",
        "raw_trajectories",
        "raw_trace",
        "raw_traces",
        "tool_outputs",
        "tool_output",
        "tool_calls",
        "tool_invocations",
        "transcript",
        "transcripts",
        "messages",
        "system_prompt",
        "user_prompt",
        "chain_of_thought",
        "cot",
        "file_diffs",
        "source_snippets",
        "stdout",
        "stderr",
    }
)

# Fragment-assembled boundary hygiene patterns (avoids self-matching public hygiene scans;
# every pattern is strictly linear O(N) with zero nested quantifiers or backtracking traps,
# and imposes no arbitrary short length caps on secret tokens).
_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("aws_key", re.compile(r"(?<![A-Za-z0-9])AK" + r"IA[A-Z0-9]{16}(?![A-Z0-9])")),
    ("github_token", re.compile(r"(?<![A-Za-z0-9])(?:gh" + r"p|gh" + r"o|gh" + r"u|gh" + r"s|gh" + r"r)_[A-Za-z0-9]{20,}")),
    ("github_pat", re.compile(r"(?<![A-Za-z0-9])github_" + r"pat_[A-Za-z0-9_]{20,}")),
    ("slack_token", re.compile(r"(?<![A-Za-z0-9])xo" + r"x[abprs]-[A-Za-z0-9-]{10,}")),
    ("stripe_key", re.compile(r"(?<![A-Za-z0-9])sk_(?:li" + r"ve|te" + r"st)_[A-Za-z0-9_-]{16,}")),
    ("provider_api_key", re.compile(r"(?<![A-Za-z0-9])sk-(?:an" + r"t|pr" + r"oj)-[A-Za-z0-9_-]{16,}")),
    ("google_key", re.compile(r"(?<![A-Za-z0-9])AI" + r"za[A-Za-z0-9_-]{35}(?![A-Za-z0-9_-])")),
    ("private_key_pem", re.compile(r"-----BEGIN [A-Z0-9 ]{0,40}PRI" + r"VATE KEY-----")),
    ("bearer_token", re.compile(r"\bBearer[ \t]{1,8}[A-Za-z0-9._~+/=-]{20,}")),
)
_HOME_PATH_RE = re.compile(
    r"(?:(?:/(?:ho"
    + r"me|Us"
    + r"ers)/[A-Za-z0-9._-]{1,256}/)"
    + r"|(?:(?:^|[^A-Za-z0-9._-])/ro"
    + r"ot/)"
    + r"|(?:[A-Za-z]:\\Us"
    + r"ers\\))"
)

_EMAIL_LOCAL_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._%+-"
)
_EMAIL_DOMAIN_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789.-"
)
_ASCII_WORD_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_"
)
_ASCII_ALPHA_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
)
_ASCII_ALNUM_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
)

_POSITIVE_SUCCESS_FIELDS = frozenset(
    {
        "success",
        "is_success",
        "ok",
        "passed",
        "pass",
        "succeeded",
        "completed",
        "resolved",
        "available",
        "verified",
    }
)
_POSITIVE_FAILURE_FIELDS = frozenset(
    {
        "failed",
        "is_failed",
        "fail",
        "failure",
        "error",
        "is_error",
        "unavailable",
        "defect",
        "defect_escaped",
        "reverted",
        "revert",
        "escaped",
    }
)
_BOOLEAN_COMPLEMENT_PAIRS: dict[str, str] = {
    "true": "false",
    "false": "true",
    "1": "0",
    "0": "1",
    "yes": "no",
    "no": "yes",
}

# Clavain Track B5 shadow presets (aligned with scripts/routing-b5-shadow-report.sh and lib-routing.sh).
B5_SHADOW_PRESET_POLARITY: dict[str, str] = {
    "b5_unavailable_rate": "lower_is_better",
    "b5_availability_rate": "higher_is_better",
    "b5_would_route_rate": "higher_is_better",
    "b5_ineligible_rate": "lower_is_better",
}

DEFAULT_POSITIVE_TOKENS = frozenset(
    {
        "1",
        "true",
        "yes",
        "defect",
        "escaped",
        "fail",
        "failed",
        "failure",
        "error",
        "revert",
        "reverted",
        "unavailable",
        "regressed",
        "hit",
        "positive",
    }
)
DEFAULT_NEGATIVE_TOKENS = frozenset(
    {
        "0",
        "false",
        "no",
        "ok",
        "pass",
        "passed",
        "clean",
        "none",
        "available",
        "success",
        "succeeded",
        "miss",
        "negative",
    }
)
DEFAULT_MISSING_TOKENS = frozenset(
    {"null", "unknown", "missing", "abandoned", "dropped", "unverifiable"}
)


def _find_email_spans(text: str, *, stop_after_first: bool = False) -> list[tuple[int, int]]:
    """Strictly O(N) non-backtracking email span finder matching R1 word-boundary semantics."""
    if "@" not in text or "." not in text:
        return []
    spans: list[tuple[int, int]] = []
    n = len(text)
    search_from = 0
    min_left = 0
    while search_from < n:
        pos = text.find("@", search_from)
        if pos == -1:
            break
        search_from = pos + 1
        if pos == 0 or pos + 3 >= n:
            continue
        if text[pos - 1] not in _EMAIL_LOCAL_CHARS or text[pos + 1] not in _EMAIL_DOMAIN_CHARS:
            continue

        # Scan left from '@' (never crossing previous span or another '@', so O(N) total).
        l_idx = pos
        has_local_alnum = False
        while l_idx > min_left and text[l_idx - 1] in _EMAIL_LOCAL_CHARS:
            l_idx -= 1
            if text[l_idx] in _ASCII_ALNUM_CHARS:
                has_local_alnum = True
        if l_idx == pos or not has_local_alnum:
            continue

        # Single strictly-forward pass over contiguous domain chars after '@'.
        # Finds the longest valid prefix ending in '.<2+ ASCII letters>' at a word boundary,
        # catching e.g. al@example.com-ops, al@example.com-, and al@example.com.1 in O(N) time.
        i = pos + 1
        has_host_alnum = False
        best_end = -1
        while i < n and text[i] in _EMAIL_DOMAIN_CHARS:
            ch = text[i]
            if ch == ".":
                if has_host_alnum:
                    j = i + 1
                    while j < n and text[j] in _ASCII_ALPHA_CHARS:
                        j += 1
                    if j - (i + 1) >= 2 and (j == n or text[j] not in _ASCII_WORD_CHARS):
                        best_end = j
                    if j > i + 1:
                        has_host_alnum = True
                        i = j
                        continue
                i += 1
            else:
                if ch in _ASCII_ALNUM_CHARS:
                    has_host_alnum = True
                i += 1

        if best_end == -1:
            continue

        spans.append((l_idx, best_end))
        if stop_after_first:
            return spans
        min_left = best_end
        search_from = max(search_from, best_end)
    return spans


def _contains_email(text: str) -> bool:
    """Return True if text contains an email address in guaranteed O(N) time."""
    return bool(_find_email_spans(text, stop_after_first=True))


def _redact_emails(text: str) -> str:
    """Replace email-like tokens with [REDACTED_EMAIL] in guaranteed O(N) time."""
    spans = _find_email_spans(text, stop_after_first=False)
    if not spans:
        return text
    parts: list[str] = []
    cursor = 0
    for start, end in spans:
        parts.append(text[cursor:start])
        parts.append("[REDACTED_EMAIL]")
        cursor = end
    parts.append(text[cursor:])
    return "".join(parts)


def _redact_error_text(msg: str) -> str:
    """Defense-in-depth sanitizer ensuring error output never echoes raw secrets or emails."""
    if not isinstance(msg, str):
        msg = str(msg)
    cleaned = msg
    for _, pat in _SECRET_PATTERNS:
        cleaned = pat.sub("[REDACTED_SECRET]", cleaned)
    cleaned = _redact_emails(cleaned)
    if len(cleaned) > 512:
        cleaned = cleaned[:512] + "... [truncated]"
    return cleaned


class HardRejectionError(ValueError):
    """Fail-closed Section 5.1 rejection error with bounded structured error output."""

    def __init__(
        self,
        errors: str | list[str],
        *,
        boundary_violation: bool = False,
        total_error_count: int | None = None,
    ) -> None:
        kept_raw: list[str] = []
        non_empty_count = 0
        first_extra_bv: str | None = None
        if isinstance(errors, str):
            if errors:
                kept_raw.append(errors)
                non_empty_count = 1
        else:
            for e in errors:
                s = e if isinstance(e, str) else str(e)
                if not s:
                    continue
                non_empty_count += 1
                if len(kept_raw) < MAX_EMITTED_ERRORS:
                    kept_raw.append(s)
                elif first_extra_bv is None and "boundary violation" in s.lower():
                    first_extra_bv = s

        if not kept_raw:
            kept_raw = ["payload rejected under section 5.1"]
            non_empty_count = 1

        actual_total = (
            total_error_count
            if (total_error_count is not None and total_error_count >= non_empty_count)
            else non_empty_count
        )

        # Ensure at least one boundary-violation diagnostic survives capping if one occurred later.
        if (
            boundary_violation
            and first_extra_bv is not None
            and not any("boundary violation" in item.lower() for item in kept_raw)
        ):
            kept_raw[-1] = first_extra_bv

        err_list = [_redact_error_text(item) for item in kept_raw]
        omitted = actual_total - len(err_list)
        if omitted > 0:
            err_list.append(f"... and {omitted} more errors (total {actual_total})")

        super().__init__("; ".join(err_list))
        self.errors = err_list
        self.error_count = actual_total
        self.boundary_violation = boundary_violation


class _StrictArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that converts CLI errors into structured rejections instead of raw exits."""

    def error(self, message: str) -> None:  # type: ignore[override]
        raise HardRejectionError(f"CLI argument error: {_redact_error_text(message)}")


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _safe_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        fval = float(value)
    except (OverflowError, ValueError, TypeError):
        return None
    if not math.isfinite(fval):
        return None
    return fval


def _is_strict_number(value: Any) -> bool:
    return _safe_float(value) is not None


def _clean_float(value: float) -> float:
    fval = _safe_float(value)
    if fval is None:
        raise HardRejectionError("non-finite or overflowing numeric value rejected")
    rounded = round(fval, 12)
    return 0.0 if rounded == 0.0 else rounded


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _format_utc(dt: datetime) -> str:
    utc_dt = dt.astimezone(timezone.utc)
    if utc_dt.microsecond:
        return utc_dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_strict_utc(value: Any, label: str, errors: list[str]) -> datetime | None:
    if not isinstance(value, str):
        errors.append(
            f"{label}: expected strict RFC 3339 UTC timestamp string (got {type(value).__name__})"
        )
        return None
    _check_clean_unicode(value, label, errors)
    dt = pv._parse_utc_rfc3339(value)
    if dt is None:
        errors.append(f"{label}: invalid RFC 3339 UTC timestamp (type=str, len={len(value)})")
        return None
    if dt.year < MIN_VALID_YEAR or dt.year > MAX_VALID_YEAR:
        errors.append(
            f"{label}: timestamp year {dt.year} out of valid bounds [{MIN_VALID_YEAR}, {MAX_VALID_YEAR}]"
        )
        return None
    return dt


def _parse_event_timestamp(value: Any, label: str, errors: list[str]) -> datetime | None:
    """Parse RFC 3339 UTC string or bounded numeric Unix epoch (seconds or ms)."""
    if isinstance(value, str):
        return _parse_strict_utc(value, label, errors)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        num = _safe_float(value)
        if num is None:
            errors.append(
                f"{label}: non-finite or overflowing numeric timestamp (type={type(value).__name__})"
            )
            return None
        # Accept Unix epoch seconds [2000..2100] or milliseconds [2000..2100].
        if 946_684_800.0 <= num <= 4_102_444_800.0:
            sec = num
        elif 946_684_800_000.0 <= num <= 4_102_444_800_000.0:
            sec = num / 1000.0
        else:
            errors.append(f"{label}: numeric timestamp out of valid UTC bounds")
            return None
        try:
            dt = datetime.fromtimestamp(sec, tz=timezone.utc)
        except (OSError, OverflowError, ValueError) as exc:
            errors.append(f"{label}: invalid numeric timestamp: {type(exc).__name__}")
            return None
        if dt.year < MIN_VALID_YEAR or dt.year > MAX_VALID_YEAR:
            errors.append(f"{label}: numeric timestamp year {dt.year} out of valid bounds")
            return None
        return dt
    errors.append(
        f"{label}: missing or invalid event timestamp (type={type(value).__name__})"
    )
    return None


def _check_clean_unicode(value: str, label: str, errors: list[str]) -> bool:
    """Reject Unicode control (Cc), format/bidi (Cf), surrogate (Cs), and Zl/Zp separators."""
    ok = True
    for ch in value:
        code = ord(ch)
        if 0xD800 <= code <= 0xDFFF:
            errors.append(f"{label}: contains disallowed Unicode surrogate U+{code:04X}")
            return False
        cat = unicodedata.category(ch)
        if cat in ("Cc", "Cf", "Cs", "Zl", "Zp"):
            errors.append(
                f"{label}: contains disallowed Unicode character U+{code:04X} (category {cat})"
            )
            ok = False
            break
    return ok


def _check_required_clean_str(value: Any, label: str, errors: list[str]) -> str | None:
    if not isinstance(value, str):
        errors.append(f"{label}: required non-empty string")
        return None
    if not pv._is_non_empty_str(value):
        errors.append(f"{label}: required non-empty string (blank or Cf-only rejected)")
        return None
    if not _check_clean_unicode(value, label, errors):
        return None
    return value


def _scan_text_for_hygiene(
    text: str,
    label: str,
    errors: list[str],
    *,
    check_paths: bool = True,
    check_emails: bool = True,
) -> bool:
    """Return True if a boundary/hygiene violation (secret/PII/local path) was detected."""
    violated = False
    for name, pat in _SECRET_PATTERNS:
        if pat.search(text):
            errors.append(f"{label}: boundary violation (matched forbidden secret pattern {name!r})")
            violated = True
    if check_emails and _contains_email(text):
        errors.append(f"{label}: boundary violation (contains personal email address)")
        violated = True
    if check_paths and _HOME_PATH_RE.search(text):
        errors.append(f"{label}: boundary violation (contains local home filesystem path)")
        violated = True
    return violated


def _scan_payload_for_raw_traces_and_hygiene(
    obj: Any,
    path: str,
    errors: list[str],
    *,
    check_paths: bool = True,
    check_emails: bool = True,
    ignore_path_keys: frozenset[str] = frozenset(),
    _depth: int = 0,
) -> bool:
    """Recursively scan parsed JSON/row objects for forbidden raw-trace keys and secrets/PII."""
    if _depth > 64:
        errors.append(f"{path}: excessive nesting depth (> 64)")
        return False
    violated = False
    if isinstance(obj, dict):
        for k, v in obj.items():
            if not isinstance(k, str):
                errors.append(f"{path}: non-string object key rejected")
                continue
            k_low = k.strip().lower()
            key_hygiene_bad = _scan_text_for_hygiene(
                k, f"{path}.<key>", errors, check_paths=check_paths, check_emails=check_emails
            )
            if key_hygiene_bad:
                violated = True
            safe_key_label = "<redacted_key>" if key_hygiene_bad else (k if len(k) <= 64 else f"{k[:64]}...")
            if k_low in FORBIDDEN_RAW_FIELDS:
                errors.append(
                    f"{path}.{k_low}: boundary violation (forbidden raw-trace field {k_low!r} excluded under section 3)"
                )
                violated = True
            _check_clean_unicode(k, f"{path}.<key>", errors)
            sub_check_paths = check_paths and (k_low not in ignore_path_keys)
            if _scan_payload_for_raw_traces_and_hygiene(
                v,
                f"{path}.{safe_key_label}",
                errors,
                check_paths=sub_check_paths,
                check_emails=check_emails,
                ignore_path_keys=ignore_path_keys,
                _depth=_depth + 1,
            ):
                violated = True
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            if _scan_payload_for_raw_traces_and_hygiene(
                item,
                f"{path}[{idx}]",
                errors,
                check_paths=check_paths,
                check_emails=check_emails,
                ignore_path_keys=ignore_path_keys,
                _depth=_depth + 1,
            ):
                violated = True
    elif isinstance(obj, str):
        _check_clean_unicode(obj, path, errors)
        if _scan_text_for_hygiene(
            obj, path, errors, check_paths=check_paths, check_emails=check_emails
        ):
            violated = True
    return violated


def _validate_clean_path_arg(path: Path | None, label: str) -> None:
    if path is None:
        return
    raw = str(path)
    if pv._has_forbidden_path_chars(raw) or pv._has_control_chars(raw):
        raise HardRejectionError(
            f"{label}: path contains forbidden control, NUL, or surrogate characters"
        )


def _read_regular_non_symlink_bytes(path: Path, max_bytes: int, label: str) -> bytes:
    """Read a bounded regular non-symlink file using O_NONBLOCK + O_NOFOLLOW + lstat/fstat."""
    _validate_clean_path_arg(path, label)
    try:
        lst = os.lstat(path)
    except OSError as exc:
        raise HardRejectionError(f"{label}: cannot inspect input file {path}: {exc}") from exc

    if stat.S_ISLNK(lst.st_mode):
        raise HardRejectionError(f"{label}: refusing symlink input file: {path}")
    if stat.S_ISDIR(lst.st_mode):
        raise HardRejectionError(f"{label}: input path is a directory, not a regular file: {path}")
    if not stat.S_ISREG(lst.st_mode):
        raise HardRejectionError(
            f"{label}: refusing non-regular input (FIFO/socket/device): {path}"
        )
    if lst.st_size > max_bytes:
        raise HardRejectionError(
            f"{label}: input size {lst.st_size} bytes exceeds maximum {max_bytes} bytes"
        )

    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = -1
    try:
        fd = os.open(str(path), flags)
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            raise HardRejectionError(
                f"{label}: refusing non-regular input (FIFO/socket/device): {path}"
            )
        if (fst.st_dev, fst.st_ino) != (lst.st_dev, lst.st_ino):
            raise HardRejectionError(f"{label}: input file changed concurrently during open: {path}")
        if fst.st_size > max_bytes:
            raise HardRejectionError(
                f"{label}: input size {fst.st_size} bytes exceeds maximum {max_bytes} bytes"
            )
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            raw = fh.read(max_bytes + 1)
    except HardRejectionError:
        raise
    except OSError as exc:
        raise HardRejectionError(f"{label}: cannot read input file {path}: {exc}") from exc
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass

    if len(raw) > max_bytes:
        raise HardRejectionError(f"{label}: input exceeds maximum {max_bytes} bytes")
    return raw


def _loads_strict_json(raw_text: str, label: str) -> Any:
    try:
        return json.loads(
            raw_text,
            object_pairs_hook=pv._reject_duplicate_keys,
            parse_constant=pv._reject_non_finite,
        )
    except pv.StrictJSONError as exc:
        raise HardRejectionError(f"{label}: {exc}") from exc
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        raise HardRejectionError(f"{label}: malformed JSON: {exc}") from exc


def _load_strict_json_file_no_symlink(path: Path, label: str) -> Any:
    raw_bytes = _read_regular_non_symlink_bytes(path, MAX_INPUT_BYTES, label)
    try:
        raw_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HardRejectionError(f"{label}: invalid UTF-8 in {path}: {exc}") from exc
    return _loads_strict_json(raw_text, label)


def _current_umask() -> int:
    cur = os.umask(0o077)
    os.umask(cur)
    return cur


def _resolve_write_mode(existing_mode: int | None, *, visibility: str) -> int:
    if existing_mode is not None:
        if visibility == "private":
            return existing_mode & 0o600
        return existing_mode
    if visibility == "private":
        return 0o600
    return 0o666 & ~_current_umask()


def _paths_collide(p1: Path, p2: Path) -> bool:
    """Return True if two paths resolve identically or point to the same existing inode."""
    if p1.resolve(strict=False) == p2.resolve(strict=False):
        return True
    try:
        st1 = os.lstat(p1)
        st2 = os.lstat(p2)
    except OSError:
        return False
    return (st1.st_dev, st1.st_ino) == (st2.st_dev, st2.st_ino)


def _backup_existing_regular_file(path: Path, label: str) -> Path:
    """Atomically back up an existing regular non-symlink file in the same directory for rollback."""
    _validate_clean_path_arg(path, label)
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    src_fd = -1
    bak_path: Path | None = None
    try:
        src_fd = os.open(str(path), flags)
        fst = os.fstat(src_fd)
        if not stat.S_ISREG(fst.st_mode):
            raise HardRejectionError(
                f"{label}: refusing to back up non-regular output path: {path}"
            )
        src_mode = stat.S_IMODE(fst.st_mode)
        bak_fd, bak_name = tempfile.mkstemp(
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".bak",
        )
        bak_path = Path(bak_name)
        with os.fdopen(src_fd, "rb") as src_fh:
            src_fd = -1
            with os.fdopen(bak_fd, "wb") as bak_fh:
                while True:
                    chunk = src_fh.read(65536)
                    if not chunk:
                        break
                    bak_fh.write(chunk)
                bak_fh.flush()
                os.fsync(bak_fh.fileno())
        os.chmod(bak_path, src_mode)
        return bak_path
    except HardRejectionError:
        if bak_path is not None:
            try:
                bak_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise
    except OSError as exc:
        if bak_path is not None:
            try:
                bak_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise HardRejectionError(
            f"{label}: failed to back up existing file before --force overwrite: {exc}"
        ) from exc
    finally:
        if src_fd >= 0:
            try:
                os.close(src_fd)
            except OSError:
                pass


def _verify_in_place_record_unchanged(path: Path, expected_sha256: str) -> None:
    """Verify --apply-record bytes still match the SHA-256 recorded at load time (prevents lost updates)."""
    live_bytes = _read_regular_non_symlink_bytes(path, MAX_INPUT_BYTES, "--apply-record")
    live_sha256 = hashlib.sha256(live_bytes).hexdigest()
    if live_sha256 != expected_sha256:
        raise HardRejectionError(
            "--apply-record: concurrent modification detected before --in-place commit "
            f"(expected sha256={expected_sha256[:16]}..., live sha256={live_sha256[:16]}...); "
            "refusing lost update"
        )


def _check_safe_output_path(path: Path, *, allow_existing: bool, label: str) -> int | None:
    """Verify output path safety via lstat; refuse symlinks/FIFOs/dirs even with --force."""
    _validate_clean_path_arg(path, label)
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise HardRejectionError(f"{label}: cannot inspect output path {path}: {exc}") from exc

    if stat.S_ISLNK(st.st_mode):
        raise HardRejectionError(f"{label}: refusing to write through symlink output path: {path}")
    if stat.S_ISDIR(st.st_mode):
        raise HardRejectionError(f"{label}: output path is a directory: {path}")
    if not stat.S_ISREG(st.st_mode):
        raise HardRejectionError(
            f"{label}: refusing to write to non-regular output path (FIFO/socket/device): {path}"
        )
    if not allow_existing:
        raise HardRejectionError(
            f"{label}: output file already exists (pass --force to overwrite): {path}"
        )
    return stat.S_IMODE(st.st_mode)


def _check_parent_creatable(path: Path, label: str) -> None:
    probe = path.parent
    while True:
        try:
            st = os.stat(probe)
        except FileNotFoundError:
            nxt = probe.parent
            if nxt == probe:
                return
            probe = nxt
            continue
        except OSError as exc:
            raise HardRejectionError(f"{label}: cannot inspect parent directory {probe}: {exc}") from exc
        if not stat.S_ISDIR(st.st_mode):
            raise HardRejectionError(f"{label}: parent path is not a directory: {probe}")
        return


def _mkdir_tracking(target_dir: Path) -> list[Path]:
    """Create missing directories up to target_dir and return the list created (for rollback)."""
    missing: list[Path] = []
    cur = target_dir
    while True:
        try:
            os.stat(cur)
            break
        except FileNotFoundError:
            missing.append(cur)
            parent = cur.parent
            if parent == cur:
                break
            cur = parent
    created: list[Path] = []
    try:
        for d in reversed(missing):
            d.mkdir()
            created.append(d)
    except BaseException:
        for d in reversed(created):
            try:
                d.rmdir()
            except OSError:
                pass
        raise
    return created


def _stage_temp_text(path: Path, text: str, *, mode: int) -> tuple[Path, list[Path]]:
    """Create parent dirs (tracked) and write+fsync+chmod a staged temp file next to path."""
    created_dirs = _mkdir_tracking(path.parent)
    tmp_path: Path | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        with os.fdopen(fd, "wb") as fh:
            fh.write(text.encode("utf-8"))
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, mode)
        return tmp_path, created_dirs
    except BaseException:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        for d in reversed(created_dirs):
            try:
                d.rmdir()
            except OSError:
                pass
        raise


def _atomic_write_text(path: Path, text: str, *, mode: int) -> None:
    tmp_path, created_dirs = _stage_temp_text(path, text, mode=mode)
    try:
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        for d in reversed(created_dirs):
            try:
                d.rmdir()
            except OSError:
                pass
        raise


def compute_payload_sha256(summary: dict[str, Any]) -> str:
    """Compute canonical SHA-256 digest per pollard-skaffen-feedback-0.1.md Section 4 & Section 7."""
    if not isinstance(summary, dict):
        raise HardRejectionError("summary must be a JSON object to compute payload_sha256")
    body = {k: v for k, v in summary.items() if k != "payload_sha256"}
    try:
        canonical = json.dumps(
            body,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise HardRejectionError(f"cannot canonicalize summary payload: {exc}") from exc
    return hashlib.sha256(canonical).hexdigest()


def canonical_evidence_ref(summary_id: str) -> str:
    """Return canonical pollard/0.2 outcome.evidence_ref format `alephspect:<summary_id>`."""
    return f"alephspect:{summary_id}"


def default_receipt_id(summary_id: str, payload_sha256: str) -> str:
    """Deterministic digest-bound receipt_id conforming to pollard ID_RE (<= 128 chars)."""
    suffix = f":sha256:{payload_sha256[:16]}"
    prefix = "alephspect-outcome:"
    max_sid = 128 - len(prefix) - len(suffix)
    sid_part = summary_id[:max_sid]
    return f"{prefix}{sid_part}{suffix}"


def validate_feedback_summary(
    summary: Any,
    *,
    require_payload_sha256: bool = True,
    observed_at_dt: datetime | None = None,
    not_before: datetime | None = None,
    not_after: datetime | None = None,
    adoption_observed_at: datetime | None = None,
    now_dt: datetime | None = None,
) -> tuple[bool, list[str], bool]:
    """Validate a pollard-skaffen-feedback/0.1 summary under Sections 3, 4, and 5.1.

    Returns (ok, errors, boundary_violation).
    """
    errors: list[str] = []
    boundary_violation = False

    if not isinstance(summary, dict):
        return False, ["root: summary payload must be a JSON object"], False

    # Raw-trace & hygiene scan first so boundary violations are always flagged.
    if _scan_payload_for_raw_traces_and_hygiene(
        summary, "root", errors, check_paths=True, check_emails=True
    ):
        boundary_violation = True

    # Reject unknown fields and missing required fields.
    for key in sorted(summary.keys()):
        if key not in FEEDBACK_ALLOWED_KEYS:
            errors.append(f"root: unknown field rejected (len={len(key)})")
    for key in sorted(FEEDBACK_REQUIRED_KEYS):
        if key not in summary:
            if key == "payload_sha256" and not require_payload_sha256:
                continue
            errors.append(f"root.{key}: missing required field")

    if summary.get("schema_version") != FEEDBACK_SCHEMA_VERSION:
        errors.append(
            f"root.schema_version: expected {FEEDBACK_SCHEMA_VERSION!r} "
            f"(got type={type(summary.get('schema_version')).__name__})"
        )

    sid = summary.get("summary_id")
    if not (isinstance(sid, str) and pv.ID_RE.fullmatch(sid)):
        errors.append(f"root.summary_id: invalid summary_id (type={type(sid).__name__})")

    approved_by = _check_required_clean_str(summary.get("approved_by"), "root.approved_by", errors)
    if approved_by is not None and "@" in approved_by:
        errors.append("root.approved_by: must name an accountable role, not a personal email or @handle")
        boundary_violation = True

    gen_dt = _parse_strict_utc(summary.get("generated_at"), "root.generated_at", errors)

    # alephspect_window
    start_dt: datetime | None = None
    end_dt: datetime | None = None
    win = summary.get("alephspect_window")
    if not isinstance(win, dict):
        errors.append("root.alephspect_window: required object {window_id, start_utc, end_utc}")
    else:
        for k in sorted(win.keys()):
            if k not in WINDOW_ALLOWED_KEYS:
                errors.append(f"root.alephspect_window: unknown field rejected (len={len(k)})")
        for k in sorted(WINDOW_ALLOWED_KEYS):
            if k not in win:
                errors.append(f"root.alephspect_window.{k}: missing required field")
        _check_required_clean_str(win.get("window_id"), "root.alephspect_window.window_id", errors)
        start_dt = _parse_strict_utc(
            win.get("start_utc"), "root.alephspect_window.start_utc", errors
        )
        end_dt = _parse_strict_utc(win.get("end_utc"), "root.alephspect_window.end_utc", errors)
        if start_dt is not None and end_dt is not None and start_dt >= end_dt:
            errors.append(
                f"root.alephspect_window: start_utc ({_format_utc(start_dt)}) must be strictly earlier than end_utc ({_format_utc(end_dt)})"
            )

    if gen_dt is not None and end_dt is not None and gen_dt < end_dt:
        errors.append(
            f"root.generated_at ({_format_utc(gen_dt)}) cannot predate alephspect_window.end_utc ({_format_utc(end_dt)})"
        )

    eff_obs_dt = observed_at_dt if observed_at_dt is not None else gen_dt
    if eff_obs_dt is not None:
        if end_dt is not None and eff_obs_dt < end_dt:
            errors.append(
                f"observed_at ({_format_utc(eff_obs_dt)}) cannot predate alephspect_window.end_utc ({_format_utc(end_dt)})"
            )
        if start_dt is not None and eff_obs_dt < start_dt:
            errors.append(
                f"observed_at ({_format_utc(eff_obs_dt)}) cannot predate alephspect_window.start_utc ({_format_utc(start_dt)})"
            )
        if not_before is not None and eff_obs_dt < not_before:
            errors.append(
                f"observed_at ({_format_utc(eff_obs_dt)}) predates lower bound ({_format_utc(not_before)})"
            )
        if not_after is not None and eff_obs_dt > not_after:
            errors.append(
                f"observed_at ({_format_utc(eff_obs_dt)}) postdates upper bound ({_format_utc(not_after)})"
            )

    # P1-1: Only strictly post-adoption observation windows (start_utc >= adoption.observed_at) are valid.
    if adoption_observed_at is not None:
        if start_dt is not None and start_dt < adoption_observed_at:
            if end_dt is not None and end_dt <= adoption_observed_at:
                errors.append(
                    f"root.alephspect_window: pre-adoption observation window "
                    f"({_format_utc(start_dt)}..{_format_utc(end_dt)}) predates adoption.observed_at "
                    f"({_format_utc(adoption_observed_at)}); only post-adoption windows "
                    f"(start_utc >= adoption.observed_at) are valid"
                )
            else:
                errors.append(
                    f"root.alephspect_window: observation window straddles adoption.observed_at "
                    f"(start_utc={_format_utc(start_dt)} < adoption.observed_at={_format_utc(adoption_observed_at)}); "
                    f"only post-adoption windows (start_utc >= adoption.observed_at) are valid"
                )
        if eff_obs_dt is not None and eff_obs_dt < adoption_observed_at:
            errors.append(
                f"observed_at ({_format_utc(eff_obs_dt)}) predates adoption.observed_at ({_format_utc(adoption_observed_at)})"
            )

    # P3-5: Reject future timestamps beyond clock-skew allowance unless explicit --now override is passed.
    ref_now = now_dt if now_dt is not None else _utc_now()
    max_future_dt = ref_now + timedelta(seconds=MAX_FUTURE_CLOCK_SKEW_SECS)
    if eff_obs_dt is not None and eff_obs_dt > max_future_dt:
        errors.append(
            f"observed_at ({_format_utc(eff_obs_dt)}) exceeds reference UTC clock "
            f"({_format_utc(ref_now)}) by more than {MAX_FUTURE_CLOCK_SKEW_SECS}s"
        )
    if end_dt is not None and end_dt > max_future_dt:
        errors.append(
            f"root.alephspect_window.end_utc ({_format_utc(end_dt)}) exceeds reference UTC clock "
            f"({_format_utc(ref_now)}) by more than {MAX_FUTURE_CLOCK_SKEW_SECS}s"
        )
    if gen_dt is not None and gen_dt > max_future_dt:
        errors.append(
            f"root.generated_at ({_format_utc(gen_dt)}) exceeds reference UTC clock "
            f"({_format_utc(ref_now)}) by more than {MAX_FUTURE_CLOCK_SKEW_SECS}s"
        )

    _check_required_clean_str(summary.get("model_family"), "root.model_family", errors)
    _check_required_clean_str(summary.get("task_class"), "root.task_class", errors)
    _check_required_clean_str(
        summary.get("selection_bias_notes"), "root.selection_bias_notes", errors
    )

    cohort_size = summary.get("cohort_size")
    if not _is_strict_int(cohort_size) or cohort_size < 0 or cohort_size > MAX_COUNT_INT:
        errors.append(
            f"root.cohort_size: required non-negative integer in [0, {MAX_COUNT_INT}] "
            f"(type={type(cohort_size).__name__})"
        )

    cov = summary.get("coverage_rate")
    miss = summary.get("missing_data_rate")
    cov_f = _safe_float(cov)
    miss_f = _safe_float(miss)
    cov_ok = cov_f is not None and (0.0 <= cov_f <= 1.0)
    miss_ok = miss_f is not None and (0.0 <= miss_f <= 1.0)
    if not cov_ok:
        errors.append(
            f"root.coverage_rate: required finite number in [0.0, 1.0] (type={type(cov).__name__})"
        )
    if not miss_ok:
        errors.append(
            f"root.missing_data_rate: required finite number in [0.0, 1.0] (type={type(miss).__name__})"
        )
    if cov_ok and miss_ok:
        assert cov_f is not None and miss_f is not None
        if (cov_f + miss_f) > COVERAGE_MISSING_SUM_MAX:
            errors.append(
                f"root.coverage_rate + root.missing_data_rate = {cov_f + miss_f:.9f} exceeds {COVERAGE_MISSING_SUM_MAX}"
            )

    # defect_escape_delta
    ded = summary.get("defect_escape_delta")
    if not isinstance(ded, dict):
        errors.append(
            "root.defect_escape_delta: required object {metric_name, polarity, baseline_rate, observed_rate, delta}"
        )
    else:
        for k in sorted(ded.keys()):
            if k not in DELTA_ALLOWED_KEYS:
                errors.append(f"root.defect_escape_delta: unknown field rejected (len={len(k)})")
        for k in sorted(DELTA_ALLOWED_KEYS):
            if k not in ded:
                errors.append(f"root.defect_escape_delta.{k}: missing required field")
        _check_required_clean_str(
            ded.get("metric_name"), "root.defect_escape_delta.metric_name", errors
        )
        pol = ded.get("polarity")
        if not (isinstance(pol, str) and pol in POLARITIES):
            errors.append(
                f"root.defect_escape_delta.polarity: must be one of {sorted(POLARITIES)} (type={type(pol).__name__})"
            )
        b_rate = ded.get("baseline_rate")
        o_rate = ded.get("observed_rate")
        d_val = ded.get("delta")
        b_f = _safe_float(b_rate)
        o_f = _safe_float(o_rate)
        d_f = _safe_float(d_val)
        if b_f is None:
            errors.append(
                f"root.defect_escape_delta.baseline_rate: required finite number (type={type(b_rate).__name__})"
            )
        if o_f is None:
            errors.append(
                f"root.defect_escape_delta.observed_rate: required finite number (type={type(o_rate).__name__})"
            )
        if d_f is None:
            errors.append(
                f"root.defect_escape_delta.delta: required finite number (type={type(d_val).__name__})"
            )
        if b_f is not None and o_f is not None and d_f is not None:
            expected_delta = o_f - b_f
            if abs(d_f - expected_delta) > DELTA_TOLERANCE:
                errors.append(
                    f"root.defect_escape_delta.delta ({d_f}) mismatches observed_rate - baseline_rate ({expected_delta}) beyond tolerance {DELTA_TOLERANCE}"
                )

    # Optional fields
    if "pollard_record_id" in summary and summary["pollard_record_id"] is not None:
        prid = summary["pollard_record_id"]
        if not (isinstance(prid, str) and pv.ID_RE.fullmatch(prid)):
            errors.append(f"root.pollard_record_id: invalid record id (type={type(prid).__name__})")
    if "insight_ref" in summary and summary["insight_ref"] is not None:
        _check_required_clean_str(summary["insight_ref"], "root.insight_ref", errors)

    # Payload integrity digest (Section 4 & 5.1)
    if require_payload_sha256:
        rec_sha = summary.get("payload_sha256")
        if not (isinstance(rec_sha, str) and pv.SHA256_RE.fullmatch(rec_sha)):
            errors.append(
                f"root.payload_sha256: must be 64 lowercase hexadecimal chars (type={type(rec_sha).__name__})"
            )
        else:
            try:
                expected_sha = compute_payload_sha256(summary)
            except HardRejectionError as exc:
                errors.extend(exc.errors)
            else:
                if rec_sha != expected_sha:
                    errors.append(
                        f"root.payload_sha256: digest mismatch (recorded={rec_sha}, computed={expected_sha})"
                    )

    return len(errors) == 0, errors, boundary_violation


def evaluate_sufficiency_and_classify(
    summary: dict[str, Any],
    *,
    min_samples: int = DEFAULT_MIN_SAMPLES,
    min_baseline_samples: int | None = None,
    baseline_samples: int | None = None,
    min_coverage: float = DEFAULT_MIN_COVERAGE,
    max_missing: float = DEFAULT_MAX_MISSING,
    min_window_days: float = DEFAULT_MIN_WINDOW_DAYS,
    min_effect: float = DEFAULT_MIN_EFFECT,
) -> dict[str, Any]:
    """Evaluate Section 5.2 sufficiency gates and classify outcome status deterministically.

    MUST ONLY be called after `validate_feedback_summary()` passes all Section 5.1 gates.
    """
    win = summary["alephspect_window"]
    start_dt = pv._parse_utc_rfc3339(win["start_utc"])
    end_dt = pv._parse_utc_rfc3339(win["end_utc"])
    assert start_dt is not None and end_dt is not None
    window_days = (end_dt - start_dt).total_seconds() / 86400.0

    cohort_size = int(summary["cohort_size"])
    coverage_rate = float(summary["coverage_rate"])
    missing_data_rate = float(summary["missing_data_rate"])
    ded = summary["defect_escape_delta"]
    polarity = str(ded["polarity"])
    delta = float(ded["delta"])

    improvement = -delta if polarity == "lower_is_better" else delta

    eff_min_baseline = min_samples if min_baseline_samples is None else min_baseline_samples

    reasons: list[str] = []
    if cohort_size < min_samples:
        reasons.append(f"cohort_size {cohort_size} < min_samples {min_samples}")
    if baseline_samples is not None and baseline_samples < eff_min_baseline:
        reasons.append(
            f"baseline_samples {baseline_samples} < min_baseline_samples {eff_min_baseline}"
        )
    if coverage_rate < min_coverage - 1e-12:
        reasons.append(f"coverage_rate {coverage_rate:.6f} < min_coverage {min_coverage:.6f}")
    if missing_data_rate > max_missing + 1e-12:
        reasons.append(f"missing_data_rate {missing_data_rate:.6f} > max_missing {max_missing:.6f}")
    if window_days < min_window_days - 1e-9:
        reasons.append(f"window_days {window_days:.6f} < min_window_days {min_window_days:.6f}")

    if reasons:
        status = "inconclusive"
        sufficient = False
    else:
        sufficient = True
        # P3-4: Require strictly nonzero directional improvement so delta == 0 is ALWAYS neutral,
        # even when --min-effect is tiny (e.g. 1e-13) or 0.
        if min_effect == 0.0:
            if improvement > 0.0:
                status = "helped"
            elif improvement < 0.0:
                status = "regressed"
            else:
                status = "neutral"
        else:
            tol = min(1e-12, abs(min_effect) * 1e-9)
            threshold = min_effect - tol
            if improvement > 0.0 and improvement >= threshold:
                status = "helped"
            elif improvement < 0.0 and -improvement >= threshold:
                status = "regressed"
            else:
                status = "neutral"

    return {
        "status": status,
        "sufficient": sufficient,
        "sufficiency_reasons": reasons,
        "window_days": _clean_float(window_days),
        "improvement": _clean_float(improvement),
        "delta": _clean_float(delta),
        "polarity": polarity,
        "thresholds": {
            "min_samples": min_samples,
            "min_baseline_samples": eff_min_baseline if baseline_samples is not None else None,
            "min_coverage": _clean_float(min_coverage),
            "max_missing": _clean_float(max_missing),
            "min_window_days": _clean_float(min_window_days),
            "min_effect": _clean_float(min_effect),
        },
    }


def _build_signed_summary(
    *,
    summary_id: str,
    approved_by: str,
    generated_at: str,
    window_id: str,
    start_utc: str,
    end_utc: str,
    model_family: str,
    task_class: str,
    cohort_size: int,
    coverage_rate: float,
    missing_data_rate: float,
    selection_bias_notes: str,
    metric_name: str,
    polarity: str,
    baseline_rate: float,
    observed_rate: float,
    delta: float | None = None,
    pollard_record_id: str | None = None,
    insight_ref: str | None = None,
) -> dict[str, Any]:
    b_r = _clean_float(baseline_rate)
    o_r = _clean_float(observed_rate)
    d_v = _clean_float(o_r - b_r) if delta is None else _clean_float(delta)
    summary: dict[str, Any] = {
        "schema_version": FEEDBACK_SCHEMA_VERSION,
        "summary_id": summary_id,
        "approved_by": approved_by,
        "generated_at": generated_at,
        "alephspect_window": {
            "window_id": window_id,
            "start_utc": start_utc,
            "end_utc": end_utc,
        },
        "model_family": model_family,
        "task_class": task_class,
        "cohort_size": int(cohort_size),
        "coverage_rate": _clean_float(coverage_rate),
        "missing_data_rate": _clean_float(missing_data_rate),
        "selection_bias_notes": selection_bias_notes,
        "defect_escape_delta": {
            "metric_name": metric_name,
            "polarity": polarity,
            "baseline_rate": b_r,
            "observed_rate": o_r,
            "delta": d_v,
        },
        "pollard_record_id": pollard_record_id,
        "insight_ref": insight_ref,
    }
    summary["payload_sha256"] = compute_payload_sha256(summary)
    return summary


def _check_cli_window_matches_summary(
    summary_win: Any,
    *,
    window_id_arg: str | None,
    window_start_arg: str | None,
    window_end_arg: str | None,
    errors: list[str],
    context_label: str,
) -> None:
    """N8: Reject conflicting CLI window flags when JSON already defines alephspect_window."""
    win_dict = summary_win if isinstance(summary_win, dict) else {}
    if window_start_arg is not None:
        cli_s = _parse_strict_utc(window_start_arg, "--window-start", errors)
        json_s = pv._parse_utc_rfc3339(win_dict.get("start_utc"))
        if cli_s is not None and (json_s is None or cli_s != json_s):
            errors.append(
                f"{context_label}: --window-start conflicts with alephspect_window.start_utc"
            )
    if window_end_arg is not None:
        cli_e = _parse_strict_utc(window_end_arg, "--window-end", errors)
        json_e = pv._parse_utc_rfc3339(win_dict.get("end_utc"))
        if cli_e is not None and (json_e is None or cli_e != json_e):
            errors.append(
                f"{context_label}: --window-end conflicts with alephspect_window.end_utc"
            )
    if window_id_arg is not None:
        json_wid = win_dict.get("window_id")
        if json_wid != window_id_arg:
            errors.append(
                f"{context_label}: --window-id conflicts with alephspect_window.window_id"
            )


def collect_from_feedback_summary(
    input_path: Path,
    *,
    observed_at_dt: datetime | None = None,
    window_id_arg: str | None = None,
    window_start_arg: str | None = None,
    window_end_arg: str | None = None,
    not_before: datetime | None = None,
    not_after: datetime | None = None,
    adoption_observed_at: datetime | None = None,
    now_dt: datetime | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate and return a pre-minted pollard-skaffen-feedback/0.1 summary payload."""
    data = _load_strict_json_file_no_symlink(input_path, "--input")
    ok, errors, boundary_violation = validate_feedback_summary(
        data,
        require_payload_sha256=True,
        observed_at_dt=observed_at_dt,
        not_before=not_before,
        not_after=not_after,
        adoption_observed_at=adoption_observed_at,
        now_dt=now_dt,
    )
    if isinstance(data, dict):
        _check_cli_window_matches_summary(
            data.get("alephspect_window"),
            window_id_arg=window_id_arg,
            window_start_arg=window_start_arg,
            window_end_arg=window_end_arg,
            errors=errors,
            context_label="feedback-summary",
        )
    if not ok or errors:
        raise HardRejectionError(errors, boundary_violation=boundary_violation)
    counts = {
        "baseline_total": None,
        "baseline_labeled": None,
        "baseline_positive": None,
        "observed_total": int(data["cohort_size"]),
        "observed_labeled": None,
        "observed_positive": None,
        "observed_missing": None,
    }
    return data, counts


def _resolve_nonneg_int_aliases(
    data: dict[str, Any],
    keys: tuple[str, ...],
    errors: list[str],
) -> int | None:
    found: list[tuple[str, int]] = []
    for key in keys:
        if key not in data:
            continue
        val = data[key]
        if not _is_strict_int(val) or val < 0 or val > MAX_COUNT_INT:
            errors.append(
                f"metrics.{key}: required non-negative integer in [0, {MAX_COUNT_INT}] "
                f"(type={type(val).__name__})"
            )
            continue
        found.append((key, int(val)))
    if not found:
        return None
    first_key, first_val = found[0]
    for other_key, other_val in found[1:]:
        if other_val != first_val:
            errors.append(
                f"metrics.{first_key} ({first_val}) conflicts with {other_key} ({other_val})"
            )
    return first_val


def collect_from_metrics_json(
    input_path: Path,
    *,
    summary_id_arg: str | None = None,
    metric_name_arg: str | None = None,
    polarity_arg: str | None = None,
    approved_by_arg: str | None = None,
    model_family_arg: str | None = None,
    task_class_arg: str | None = None,
    selection_bias_notes_arg: str | None = None,
    window_id_arg: str | None = None,
    window_start_arg: str | None = None,
    window_end_arg: str | None = None,
    observed_at_arg: str | None = None,
    pollard_record_id_arg: str | None = None,
    insight_ref_arg: str | None = None,
    not_before: datetime | None = None,
    not_after: datetime | None = None,
    adoption_observed_at: datetime | None = None,
    now_dt: datetime | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Read a metrics-json snapshot (or pre-minted feedback summary) and return a verified summary."""
    data = _load_strict_json_file_no_symlink(input_path, "--input")
    if not isinstance(data, dict):
        raise HardRejectionError("--input: metrics-json payload must be a JSON object")

    # If the payload declares schema_version == pollard-skaffen-feedback/0.1, run strict feedback verification.
    if data.get("schema_version") == FEEDBACK_SCHEMA_VERSION:
        obs_dt: datetime | None = None
        if observed_at_arg is not None:
            ts_errs: list[str] = []
            obs_dt = _parse_strict_utc(observed_at_arg, "--observed-at", ts_errs)
            if ts_errs:
                raise HardRejectionError(ts_errs)
        ok, errors, boundary_violation = validate_feedback_summary(
            data,
            require_payload_sha256=True,
            observed_at_dt=obs_dt,
            not_before=not_before,
            not_after=not_after,
            adoption_observed_at=adoption_observed_at,
            now_dt=now_dt,
        )
        _check_cli_window_matches_summary(
            data.get("alephspect_window"),
            window_id_arg=window_id_arg,
            window_start_arg=window_start_arg,
            window_end_arg=window_end_arg,
            errors=errors,
            context_label="metrics-json",
        )
        if not ok or errors:
            raise HardRejectionError(errors, boundary_violation=boundary_violation)
        counts = {
            "baseline_total": None,
            "baseline_labeled": None,
            "baseline_positive": None,
            "observed_total": int(data["cohort_size"]),
            "observed_labeled": None,
            "observed_positive": None,
            "observed_missing": None,
        }
        return data, counts

    errors: list[str] = []
    boundary_violation = _scan_payload_for_raw_traces_and_hygiene(
        data, "metrics", errors, check_paths=True, check_emails=True
    )

    for k in sorted(data.keys()):
        if k not in METRICS_JSON_ALLOWED_KEYS:
            errors.append(f"metrics: unknown field rejected (len={len(k)})")

    if "schema_version" in data and data["schema_version"] is not None:
        if data["schema_version"] not in METRICS_SNAPSHOT_VERSIONS:
            errors.append(
                f"metrics.schema_version: unsupported schema_version "
                f"(type={type(data['schema_version']).__name__})"
            )

    summary_id = data.get("summary_id") if "summary_id" in data else summary_id_arg
    if not (isinstance(summary_id, str) and pv.ID_RE.fullmatch(summary_id)):
        errors.append(f"metrics.summary_id: required valid ID (type={type(summary_id).__name__})")

    metric_name = data.get("metric_name") if "metric_name" in data else metric_name_arg
    metric_name = _check_required_clean_str(metric_name, "metrics.metric_name", errors)

    polarity = data.get("polarity") if "polarity" in data else polarity_arg
    if not (isinstance(polarity, str) and polarity in POLARITIES):
        errors.append(
            f"metrics.polarity: must be one of {sorted(POLARITIES)} (type={type(polarity).__name__})"
        )

    # Attribution defaults (if present in JSON or CLI, validate strictly; never accept blank/Cf-only).
    if "approved_by" in data:
        approved_by = _check_required_clean_str(data.get("approved_by"), "metrics.approved_by", errors)
    elif approved_by_arg is not None:
        approved_by = _check_required_clean_str(approved_by_arg, "--approved-by", errors)
    else:
        approved_by = "alephspect-collector"
    if approved_by is not None and "@" in approved_by:
        errors.append("metrics.approved_by: must name an accountable role, not email or @handle")
        boundary_violation = True

    if "model_family" in data:
        model_family = _check_required_clean_str(data.get("model_family"), "metrics.model_family", errors)
    elif model_family_arg is not None:
        model_family = _check_required_clean_str(model_family_arg, "--model-family", errors)
    else:
        model_family = "unspecified"

    if "task_class" in data:
        task_class = _check_required_clean_str(data.get("task_class"), "metrics.task_class", errors)
    elif task_class_arg is not None:
        task_class = _check_required_clean_str(task_class_arg, "--task-class", errors)
    else:
        task_class = "telemetry-outcome"

    if "selection_bias_notes" in data:
        selection_bias_notes = _check_required_clean_str(
            data.get("selection_bias_notes"), "metrics.selection_bias_notes", errors
        )
    elif selection_bias_notes_arg is not None:
        selection_bias_notes = _check_required_clean_str(
            selection_bias_notes_arg, "--selection-bias-notes", errors
        )
    else:
        selection_bias_notes = (
            "Offline metrics-json snapshot; unmodeled selection filters outside provided aggregate counts."
        )

    # Counts vs pre-computed rates (P2-1 & P2-4: strict alias reconciliation + rate-from-count check)
    bc_val = _resolve_nonneg_int_aliases(data, ("baseline_count",), errors)
    be_val = _resolve_nonneg_int_aliases(data, ("baseline_events", "baseline_total"), errors)
    oc_val = _resolve_nonneg_int_aliases(data, ("observed_count",), errors)
    oe_val = _resolve_nonneg_int_aliases(data, ("observed_events", "observed_total"), errors)
    obs_sessions_val = _resolve_nonneg_int_aliases(data, ("observed_sessions",), errors)
    missing_count = _resolve_nonneg_int_aliases(data, ("missing_count", "missing_sessions"), errors)
    cohort_size = _resolve_nonneg_int_aliases(
        data, ("cohort_size", "sample_size", "expected_sessions"), errors
    )

    if oe_val is not None and obs_sessions_val is not None and oe_val != obs_sessions_val:
        errors.append(
            f"metrics.observed_sessions ({obs_sessions_val}) conflicts with observed_events/observed_total ({oe_val})"
        )

    has_bc = "baseline_count" in data
    has_be = ("baseline_events" in data) or ("baseline_total" in data)
    has_oc = "observed_count" in data
    has_oe = ("observed_events" in data) or ("observed_total" in data)
    has_any_counts = has_bc or has_be or has_oc or has_oe
    has_all_counts = has_bc and has_be and has_oc and has_oe
    has_any_rates = ("baseline_rate" in data) or ("observed_rate" in data)
    has_all_rates = ("baseline_rate" in data) and ("observed_rate" in data)

    if not has_any_counts and not has_any_rates:
        errors.append(
            "metrics: must supply either (baseline_count, baseline_events/baseline_total, "
            "observed_count, observed_events/observed_total) or (baseline_rate, observed_rate)"
        )
    if has_any_counts and not has_all_counts:
        missing_ck: list[str] = []
        if not has_bc:
            missing_ck.append("baseline_count")
        if not has_be:
            missing_ck.append("baseline_events/baseline_total")
        if not has_oc:
            missing_ck.append("observed_count")
        if not has_oe:
            missing_ck.append("observed_events/observed_total")
        errors.append(f"metrics: incomplete count specification; missing {', '.join(missing_ck)}")
    if has_any_rates and not has_all_rates:
        errors.append("metrics: must provide both baseline_rate and observed_rate when using rates")

    recomputed_baseline_rate: float | None = None
    recomputed_observed_rate: float | None = None
    baseline_rate: float | None = None
    observed_rate: float | None = None
    baseline_labeled: int | None = None
    baseline_positive: int | None = None
    observed_labeled: int | None = obs_sessions_val
    observed_positive: int | None = None

    if has_all_counts and bc_val is not None and be_val is not None and oc_val is not None and oe_val is not None:
        if be_val <= 0:
            errors.append("metrics.baseline_events: must be > 0 to compute baseline_rate")
        elif bc_val > be_val:
            errors.append(
                f"metrics.baseline_count ({bc_val}) cannot exceed baseline_events ({be_val})"
            )
        else:
            baseline_positive = bc_val
            baseline_labeled = be_val
            recomputed_baseline_rate = bc_val / be_val
            baseline_rate = recomputed_baseline_rate

        if oe_val == 0:
            if oc_val > 0:
                errors.append(
                    f"metrics.observed_count ({oc_val}) cannot exceed observed_events (0)"
                )
            else:
                observed_positive = 0
                observed_labeled = 0
                observed_rate = recomputed_baseline_rate if recomputed_baseline_rate is not None else 0.0
        elif oc_val > oe_val:
            errors.append(
                f"metrics.observed_count ({oc_val}) cannot exceed observed_events ({oe_val})"
            )
        else:
            observed_positive = oc_val
            observed_labeled = oe_val
            recomputed_observed_rate = oc_val / oe_val
            observed_rate = recomputed_observed_rate

    if has_all_rates:
        br_f = _safe_float(data["baseline_rate"])
        or_f = _safe_float(data["observed_rate"])
        if br_f is None:
            errors.append(
                f"metrics.baseline_rate: required finite number (type={type(data['baseline_rate']).__name__})"
            )
        if or_f is None:
            errors.append(
                f"metrics.observed_rate: required finite number (type={type(data['observed_rate']).__name__})"
            )
        if br_f is not None and or_f is not None:
            if (
                recomputed_baseline_rate is not None
                and abs(br_f - recomputed_baseline_rate) > RATE_COUNT_TOLERANCE
            ):
                errors.append(
                    f"metrics.baseline_rate ({br_f}) conflicts with recomputed "
                    f"baseline_count/baseline_events ({recomputed_baseline_rate:.9f}) "
                    f"beyond tolerance {RATE_COUNT_TOLERANCE}"
                )
            if (
                recomputed_observed_rate is not None
                and abs(or_f - recomputed_observed_rate) > RATE_COUNT_TOLERANCE
            ):
                errors.append(
                    f"metrics.observed_rate ({or_f}) conflicts with recomputed "
                    f"observed_count/observed_events ({recomputed_observed_rate:.9f}) "
                    f"beyond tolerance {RATE_COUNT_TOLERANCE}"
                )
            baseline_rate = br_f
            observed_rate = or_f

    explicit_delta: float | None = None
    if "delta" in data:
        dv_f = _safe_float(data["delta"])
        if dv_f is None:
            errors.append(
                f"metrics.delta: required finite number (type={type(data['delta']).__name__})"
            )
        else:
            if baseline_rate is not None and observed_rate is not None:
                if abs(dv_f - (observed_rate - baseline_rate)) > DELTA_TOLERANCE:
                    errors.append(
                        f"metrics.delta ({dv_f}) mismatches observed_rate - baseline_rate "
                        f"({observed_rate - baseline_rate}) beyond tolerance {DELTA_TOLERANCE}"
                    )
            if recomputed_baseline_rate is not None and recomputed_observed_rate is not None:
                recomputed_delta = recomputed_observed_rate - recomputed_baseline_rate
                if abs(dv_f - recomputed_delta) > RATE_COUNT_TOLERANCE:
                    errors.append(
                        f"metrics.delta ({dv_f}) conflicts with recomputed count delta "
                        f"({recomputed_delta:.9f}) beyond tolerance {RATE_COUNT_TOLERANCE}"
                    )
            explicit_delta = dv_f

    # Cohort size / session counts / coverage_rate / missing_data_rate (P2-1 & N2)
    explicit_cohort_size = cohort_size
    if cohort_size is None:
        if observed_labeled is not None and missing_count is not None:
            cohort_size = observed_labeled + missing_count
        elif not any(k in data for k in ("cohort_size", "sample_size", "expected_sessions")):
            errors.append(
                "metrics: required cohort_size/sample_size/expected_sessions "
                "(or both observed and missing counts to derive cohort_size and coverage)"
            )

    if cohort_size is not None and observed_labeled is not None:
        if observed_labeled > cohort_size:
            errors.append(
                f"metrics: observed ({observed_labeled}) cannot exceed cohort_size/expected_sessions ({cohort_size})"
            )
    if cohort_size is not None and missing_count is not None:
        if missing_count > cohort_size:
            errors.append(
                f"metrics: missing ({missing_count}) cannot exceed cohort_size/expected_sessions ({cohort_size})"
            )
    if cohort_size is not None and observed_labeled is not None and missing_count is not None:
        if observed_labeled + missing_count != cohort_size:
            errors.append(
                f"metrics: observed ({observed_labeled}) + missing ({missing_count}) = "
                f"{observed_labeled + missing_count} must equal expected cohort_size ({cohort_size})"
            )

    explicit_cov: float | None = None
    explicit_miss: float | None = None
    cov_key_invalid = False
    miss_key_invalid = False
    if "coverage_rate" in data:
        cv_f = _safe_float(data["coverage_rate"])
        if cv_f is None or not (0.0 <= cv_f <= 1.0):
            errors.append(
                f"metrics.coverage_rate: required finite number in [0.0, 1.0] "
                f"(type={type(data['coverage_rate']).__name__})"
            )
            cov_key_invalid = True
        else:
            explicit_cov = cv_f
    if "missing_data_rate" in data:
        mv_f = _safe_float(data["missing_data_rate"])
        if mv_f is None or not (0.0 <= mv_f <= 1.0):
            errors.append(
                f"metrics.missing_data_rate: required finite number in [0.0, 1.0] "
                f"(type={type(data['missing_data_rate']).__name__})"
            )
            miss_key_invalid = True
        else:
            explicit_miss = mv_f

    coverage_rate: float | None = explicit_cov
    missing_data_rate: float | None = explicit_miss

    # P2-1: ALWAYS recompute coverage_rate / missing_data_rate from counts when counts are present,
    # and reject any explicit rate that contradicts the counts!
    has_coverage_counts = (
        (observed_labeled is not None and explicit_cohort_size is not None)
        or (observed_labeled is not None and missing_count is not None)
        or (missing_count is not None and explicit_cohort_size is not None)
    )
    if cohort_size is not None and cohort_size > 0:
        if observed_labeled is not None:
            recomputed_cov = observed_labeled / cohort_size
            if explicit_cov is not None:
                if abs(explicit_cov - recomputed_cov) > RATE_COUNT_TOLERANCE:
                    errors.append(
                        f"metrics.coverage_rate ({explicit_cov}) conflicts with recomputed "
                        f"observed/expected ({recomputed_cov:.9f}) beyond tolerance {RATE_COUNT_TOLERANCE}"
                    )
            else:
                coverage_rate = recomputed_cov
        if missing_count is not None:
            recomputed_miss = missing_count / cohort_size
            if explicit_miss is not None:
                if abs(explicit_miss - recomputed_miss) > RATE_COUNT_TOLERANCE:
                    errors.append(
                        f"metrics.missing_data_rate ({explicit_miss}) conflicts with recomputed "
                        f"missing/expected ({recomputed_miss:.9f}) beyond tolerance {RATE_COUNT_TOLERANCE}"
                    )
            else:
                missing_data_rate = recomputed_miss
    elif cohort_size == 0 and has_coverage_counts:
        if explicit_cov is not None and explicit_cov > 0.0:
            errors.append(
                f"metrics.coverage_rate ({explicit_cov}) cannot be > 0.0 when cohort_size is 0"
            )
        if explicit_miss is not None and explicit_miss > 0.0:
            errors.append(
                f"metrics.missing_data_rate ({explicit_miss}) cannot be > 0.0 when cohort_size is 0"
            )
        if coverage_rate is None and missing_data_rate is None:
            coverage_rate = 0.0
            missing_data_rate = 0.0

    # N2: NEVER silently default coverage_rate = 1.0 when coverage is omitted!
    if coverage_rate is None and missing_data_rate is None:
        if not cov_key_invalid and not miss_key_invalid:
            errors.append(
                "metrics.coverage_rate: missing required coverage_rate, missing_data_rate, or "
                "complete coverage counts (observed_sessions/observed_events + expected_sessions/cohort_size "
                "or observed_sessions/observed_events + missing_sessions/missing_count)"
            )
    elif coverage_rate is not None and missing_data_rate is None:
        missing_data_rate = max(0.0, 1.0 - coverage_rate)
    elif coverage_rate is None and missing_data_rate is not None:
        coverage_rate = max(0.0, 1.0 - missing_data_rate)

    if (
        coverage_rate is not None
        and missing_data_rate is not None
        and (coverage_rate + missing_data_rate) > COVERAGE_MISSING_SUM_MAX
    ):
        errors.append(
            f"metrics: coverage_rate + missing_data_rate ({coverage_rate + missing_data_rate:.9f}) exceeds {COVERAGE_MISSING_SUM_MAX}"
        )

    # Timestamps and window bounds (N1 & N8)
    obs_dt: datetime | None = None
    if observed_at_arg is not None:
        obs_dt = _parse_strict_utc(observed_at_arg, "--observed-at", errors)
    elif "observed_at" in data and data["observed_at"] is not None:
        obs_dt = _parse_strict_utc(data["observed_at"], "metrics.observed_at", errors)

    gen_dt: datetime | None = None
    if "generated_at" in data and data["generated_at"] is not None:
        gen_dt = _parse_strict_utc(data["generated_at"], "metrics.generated_at", errors)
    elif obs_dt is not None:
        gen_dt = obs_dt

    win_start_dt: datetime | None = None
    win_end_dt: datetime | None = None
    win_id: str | None = window_id_arg

    if "alephspect_window" in data and data["alephspect_window"] is not None:
        wobj = data["alephspect_window"]
        if not isinstance(wobj, dict):
            errors.append("metrics.alephspect_window: must be an object")
        else:
            for k in sorted(wobj.keys()):
                if k not in WINDOW_ALLOWED_KEYS:
                    errors.append(f"metrics.alephspect_window: unknown field rejected (len={len(k)})")
            win_id = _check_required_clean_str(
                wobj.get("window_id"), "metrics.alephspect_window.window_id", errors
            )
            win_start_dt = _parse_strict_utc(
                wobj.get("start_utc"), "metrics.alephspect_window.start_utc", errors
            )
            win_end_dt = _parse_strict_utc(
                wobj.get("end_utc"), "metrics.alephspect_window.end_utc", errors
            )
            # N8: Reject conflicting CLI window flags or duplicate top-level window keys.
            if window_start_arg is not None:
                cli_ws = _parse_strict_utc(window_start_arg, "--window-start", errors)
                if cli_ws is not None and win_start_dt is not None and cli_ws != win_start_dt:
                    errors.append(
                        "metrics: --window-start conflicts with metrics.alephspect_window.start_utc"
                    )
            if window_end_arg is not None:
                cli_we = _parse_strict_utc(window_end_arg, "--window-end", errors)
                if cli_we is not None and win_end_dt is not None and cli_we != win_end_dt:
                    errors.append(
                        "metrics: --window-end conflicts with metrics.alephspect_window.end_utc"
                    )
            if window_id_arg is not None and win_id is not None and window_id_arg != win_id:
                errors.append(
                    "metrics: --window-id conflicts with metrics.alephspect_window.window_id"
                )
            if "start_utc" in data and data["start_utc"] is not None:
                top_ws = _parse_strict_utc(data["start_utc"], "metrics.start_utc", errors)
                if top_ws is not None and win_start_dt is not None and top_ws != win_start_dt:
                    errors.append(
                        "metrics.start_utc conflicts with metrics.alephspect_window.start_utc"
                    )
            if "end_utc" in data and data["end_utc"] is not None:
                top_we = _parse_strict_utc(data["end_utc"], "metrics.end_utc", errors)
                if top_we is not None and win_end_dt is not None and top_we != win_end_dt:
                    errors.append(
                        "metrics.end_utc conflicts with metrics.alephspect_window.end_utc"
                    )
            if "window_id" in data and data["window_id"] is not None:
                top_wid = _check_required_clean_str(data["window_id"], "metrics.window_id", errors)
                if top_wid is not None and win_id is not None and top_wid != win_id:
                    errors.append(
                        "metrics.window_id conflicts with metrics.alephspect_window.window_id"
                    )
    else:
        json_wid: str | None = None
        if "window_id" in data and data["window_id"] is not None:
            json_wid = _check_required_clean_str(data["window_id"], "metrics.window_id", errors)
            if window_id_arg is not None and json_wid is not None and window_id_arg != json_wid:
                errors.append("metrics: --window-id conflicts with metrics.window_id")
            win_id = json_wid
        json_ws: datetime | None = None
        cli_ws_only: datetime | None = None
        if "start_utc" in data and data["start_utc"] is not None:
            json_ws = _parse_strict_utc(data["start_utc"], "metrics.start_utc", errors)
        if window_start_arg is not None:
            cli_ws_only = _parse_strict_utc(window_start_arg, "--window-start", errors)
        if json_ws is not None and cli_ws_only is not None and json_ws != cli_ws_only:
            errors.append("metrics: --window-start conflicts with metrics.start_utc")
        win_start_dt = cli_ws_only if cli_ws_only is not None else json_ws

        json_we: datetime | None = None
        cli_we_only: datetime | None = None
        if "end_utc" in data and data["end_utc"] is not None:
            json_we = _parse_strict_utc(data["end_utc"], "metrics.end_utc", errors)
        if window_end_arg is not None:
            cli_we_only = _parse_strict_utc(window_end_arg, "--window-end", errors)
        if json_we is not None and cli_we_only is not None and json_we != cli_we_only:
            errors.append("metrics: --window-end conflicts with metrics.end_utc")
        win_end_dt = cli_we_only if cli_we_only is not None else json_we

    if "window_days" in data and data["window_days"] is not None:
        wd = data["window_days"]
        wd_f = _safe_float(wd)
        if wd_f is None or wd_f <= 0.0 or wd_f > MAX_WINDOW_DAYS:
            errors.append(
                f"metrics.window_days: required finite number in (0, {MAX_WINDOW_DAYS:g}] days "
                f"(type={type(wd).__name__})"
            )
        else:
            try:
                delta_td = timedelta(days=wd_f)
                if win_start_dt is not None and win_end_dt is not None:
                    actual_days = (win_end_dt - win_start_dt).total_seconds() / 86400.0
                    if abs(actual_days - wd_f) > 1e-4:
                        errors.append(
                            f"metrics.window_days ({wd_f}) conflicts with start_utc..end_utc ({actual_days:.6f}d)"
                        )
                elif win_end_dt is not None:
                    win_start_dt = win_end_dt - delta_td
                elif win_start_dt is not None:
                    win_end_dt = win_start_dt + delta_td
                else:
                    # N1: NEVER fabricate alephspect_window from current clock / --now!
                    if gen_dt is not None and obs_dt is not None:
                        anchor: datetime | None = min(gen_dt, obs_dt)
                    elif gen_dt is not None:
                        anchor = gen_dt
                    elif obs_dt is not None:
                        anchor = obs_dt
                    else:
                        anchor = None
                    if anchor is not None:
                        win_end_dt = anchor
                        win_start_dt = anchor - delta_td
                    else:
                        errors.append(
                            "metrics: undated snapshot with window_days requires an explicit timestamp anchor "
                            "(alephspect_window, start_utc/end_utc, --window-start/--window-end, "
                            "observed_at, generated_at, or --observed-at); refusing to fabricate window ending now"
                        )
            except (OverflowError, ValueError) as exc:
                errors.append(f"metrics.window_days: timestamp range overflow: {type(exc).__name__}")
            if win_id is None:
                win_id = f"window-{wd_f:g}d"
    elif win_start_dt is None or win_end_dt is None:
        errors.append(
            "metrics: must supply observation window via alephspect_window, start_utc/end_utc "
            "(or --window-start/--window-end), or window_days with an explicit timestamp anchor"
        )

    if win_start_dt is not None and win_end_dt is not None:
        if win_start_dt >= win_end_dt:
            errors.append("metrics: window start_utc must be strictly earlier than end_utc")
        if win_start_dt.year < MIN_VALID_YEAR or win_end_dt.year > MAX_VALID_YEAR:
            errors.append("metrics: window timestamps out of valid year bounds")

    if gen_dt is None and win_end_dt is not None:
        gen_dt = win_end_dt
    if win_id is None and win_start_dt is not None and win_end_dt is not None:
        win_id = f"{win_start_dt.strftime('%Y%m%dT%H%M%SZ')}..{win_end_dt.strftime('%Y%m%dT%H%M%SZ')}"

    prid = data.get("pollard_record_id") if "pollard_record_id" in data else pollard_record_id_arg
    iref = data.get("insight_ref") if "insight_ref" in data else insight_ref_arg

    if errors:
        raise HardRejectionError(errors, boundary_violation=boundary_violation)

    assert (
        summary_id is not None
        and approved_by is not None
        and gen_dt is not None
        and win_id is not None
        and win_start_dt is not None
        and win_end_dt is not None
        and model_family is not None
        and task_class is not None
        and cohort_size is not None
        and coverage_rate is not None
        and missing_data_rate is not None
        and selection_bias_notes is not None
        and metric_name is not None
        and polarity is not None
        and baseline_rate is not None
        and observed_rate is not None
    )

    summary = _build_signed_summary(
        summary_id=summary_id,
        approved_by=approved_by,
        generated_at=_format_utc(gen_dt),
        window_id=win_id,
        start_utc=_format_utc(win_start_dt),
        end_utc=_format_utc(win_end_dt),
        model_family=model_family,
        task_class=task_class,
        cohort_size=cohort_size,
        coverage_rate=coverage_rate,
        missing_data_rate=missing_data_rate,
        selection_bias_notes=selection_bias_notes,
        metric_name=metric_name,
        polarity=polarity,
        baseline_rate=baseline_rate,
        observed_rate=observed_rate,
        delta=explicit_delta,
        pollard_record_id=prid,
        insight_ref=iref,
    )

    ok, val_errors, val_bv = validate_feedback_summary(
        summary,
        require_payload_sha256=True,
        observed_at_dt=obs_dt,
        not_before=not_before,
        not_after=not_after,
        adoption_observed_at=adoption_observed_at,
        now_dt=now_dt,
    )
    if not ok:
        raise HardRejectionError(val_errors, boundary_violation=boundary_violation or val_bv)

    counts = {
        "baseline_total": baseline_labeled,
        "baseline_labeled": baseline_labeled,
        "baseline_positive": baseline_positive,
        "observed_total": cohort_size,
        "observed_labeled": observed_labeled,
        "observed_positive": observed_positive,
        "observed_missing": missing_count
        if missing_count is not None
        else (cohort_size - observed_labeled if observed_labeled is not None else None),
    }
    return summary, counts


def _extract_shadow_row_timestamp(row: dict[str, Any], label: str, errors: list[str]) -> datetime | None:
    for key in ("ts", "timestamp", "observed_at", "created_at", "timestamp_ms"):
        if key in row and row[key] is not None:
            return _parse_event_timestamp(row[key], f"{label}.{key}", errors)
    errors.append(
        f"{label}: missing required timestamp field (expected one of ts, timestamp, observed_at, created_at, timestamp_ms)"
    )
    return None


def _classify_scalar_outcome(
    value: Any,
    label: str,
    errors: list[str],
    *,
    field_name: str | None = None,
    polarity: str | None = None,
    positive_tokens: frozenset[str] | None = None,
    negative_tokens: frozenset[str] | None = None,
) -> tuple[bool, int]:
    """Return (is_labeled, positive_0_or_1) from a scalar outcome value."""
    fn_low = (field_name or "").strip().lower()

    # N3: Run ambiguous-field / polarity check BEFORE branching on value type so string
    # ("true"/"1") and SQLite TEXT values are caught identically to booleans and ints.
    if positive_tokens is None:
        if fn_low in _POSITIVE_SUCCESS_FIELDS and polarity == "lower_is_better":
            errors.append(
                f"{label}: ambiguous field {fn_low!r} with polarity 'lower_is_better'; "
                "pass explicit --positive-values (e.g. --positive-values false --negative-values true) "
                "or use polarity 'higher_is_better'"
            )
            return False, 0
        if fn_low in _POSITIVE_FAILURE_FIELDS and polarity == "higher_is_better":
            errors.append(
                f"{label}: ambiguous field {fn_low!r} with polarity 'higher_is_better'; "
                "pass explicit --positive-values (e.g. --positive-values false --negative-values true) "
                "or use polarity 'lower_is_better'"
            )
            return False, 0

    if value is None:
        return False, 0

    def _match_explicit_tokens(tok: str, kind_desc: str) -> tuple[bool, int]:
        assert positive_tokens is not None
        if tok in positive_tokens:
            return True, 1
        if negative_tokens is not None:
            if tok in negative_tokens:
                return True, 0
            errors.append(f"{label}: {kind_desc} does not match --positive-values/--negative-values")
            return False, 0
        # N3: Without explicit --negative-values, only accept the exact boolean-like complement
        # of a token in --positive-values; reject all unrecognized/non-boolean tokens fail-closed!
        complement = _BOOLEAN_COMPLEMENT_PAIRS.get(tok)
        if complement is not None and complement in positive_tokens:
            return True, 0
        errors.append(
            f"{label}: unrecognized {kind_desc} for --positive-values; "
            "pass explicit --negative-values/--event-negative-values for non-boolean token sets"
        )
        return False, 0

    if isinstance(value, bool):
        if positive_tokens is not None:
            return _match_explicit_tokens("true" if value else "false", "boolean outcome")
        return True, 1 if value else 0

    if isinstance(value, int):
        if value not in (0, 1):
            errors.append(f"{label}: numeric outcome must be binary 0 or 1 (type=int)")
            return False, 0
        if positive_tokens is not None:
            return _match_explicit_tokens(str(value), "numeric outcome")
        return True, int(value)

    if isinstance(value, float):
        if not math.isfinite(value):
            errors.append(f"{label}: non-finite numeric outcome rejected")
            return False, 0
        if value not in (0.0, 1.0):
            errors.append(f"{label}: numeric outcome must be binary 0 or 1 (type=float)")
            return False, 0
        ival = int(value)
        if positive_tokens is not None:
            return _match_explicit_tokens(str(ival), "numeric outcome")
        return True, ival

    if isinstance(value, str):
        _check_clean_unicode(value, label, errors)
        tok = value.strip().lower()
        if not tok or tok in DEFAULT_MISSING_TOKENS:
            return False, 0
        if positive_tokens is not None:
            return _match_explicit_tokens(tok, f"outcome token (type=str, len={len(value)})")
        if polarity == "higher_is_better":
            errors.append(
                f"{label}: string outcome with polarity 'higher_is_better' requires explicit "
                "--positive-values (and optional --negative-values)"
            )
            return False, 0
        if tok in DEFAULT_POSITIVE_TOKENS:
            return True, 1
        if tok in DEFAULT_NEGATIVE_TOKENS:
            return True, 0
        errors.append(f"{label}: unrecognized outcome token (type=str, len={len(value)})")
        return False, 0
    errors.append(f"{label}: unsupported outcome value type {type(value).__name__}")
    return False, 0


def _classify_b5_shadow_row(
    row: dict[str, Any],
    metric_name: str,
    label: str,
    errors: list[str],
    *,
    polarity: str | None = None,
    event_field: str | None = None,
    positive_tokens: frozenset[str] | None = None,
    negative_tokens: frozenset[str] | None = None,
) -> tuple[bool, int]:
    """Classify a Clavain B5 / routing shadow JSONL row into (is_labeled, positive_0_or_1)."""
    if row.get("missing") is True or row.get("label_missing") is True:
        return False, 0
    if isinstance(row.get("state"), str) and row["state"].strip().upper() == "UNVERIFIABLE":
        return False, 0

    if event_field is not None:
        if event_field not in row:
            errors.append(f"{label}: missing requested --event-field {event_field!r}")
            return False, 0
        val = row[event_field]
        if isinstance(val, list):
            return True, 1 if len(val) > 0 else 0
        return _classify_scalar_outcome(
            val,
            f"{label}.{event_field}",
            errors,
            field_name=event_field,
            polarity=polarity,
            positive_tokens=positive_tokens,
            negative_tokens=negative_tokens,
        )

    # Extract normalized B5 shadow category from structured fields or [B5-shadow] line/evidence text.
    raw_text_parts: list[str] = []
    for tkey in ("line", "message", "evidence"):
        tv = row.get(tkey)
        if isinstance(tv, str) and tv.strip():
            raw_text_parts.append(tv.lower())
    raw_text = " ".join(raw_text_parts)

    raw_tag = ""
    for skey in ("event", "status", "decision", "verdict", "decision_type"):
        sv = row.get(skey)
        if isinstance(sv, str) and sv.strip():
            raw_tag = sv.strip().lower()
            break

    if raw_tag in DEFAULT_MISSING_TOKENS:
        return False, 0

    is_unavail = (
        row.get("available") is False
        or raw_tag in ("unavailable", "endpoint-unreachable", "interfer_down")
        or ("unavailable" in raw_text and ("b5-shadow" in raw_text or "interfer" in raw_text))
    )
    is_inelig = (
        row.get("eligible") is False
        or raw_tag in ("ineligible", "agent-ineligible")
        or ("ineligible" in raw_text)
    )
    wr = row.get("would_route")
    wrl = row.get("would_route_locally")
    is_would_route = (
        wrl is True
        or wr is True
        or (isinstance(wr, list) and len(wr) > 0)
        or raw_tag in ("would_route", "would_route_locally", "would route locally", "local")
        or ("would route locally" in raw_text)
    )
    has_b5_signal = (
        is_unavail
        or is_inelig
        or is_would_route
        or ("available" in row and isinstance(row.get("available"), bool))
        or ("eligible" in row and isinstance(row.get("eligible"), bool))
        or ("would_route" in row and isinstance(row.get("would_route"), (bool, list)))
        or ("would_route_locally" in row and isinstance(row.get("would_route_locally"), bool))
        or raw_tag in ("available", "cloud", "passthrough", "override", "skipped")
        or ("b5-shadow" in raw_text)
    )

    if metric_name == "b5_unavailable_rate" and has_b5_signal:
        return True, 1 if is_unavail else 0
    if metric_name == "b5_availability_rate" and has_b5_signal:
        return True, 0 if is_unavail else 1
    if metric_name == "b5_would_route_rate" and has_b5_signal:
        return True, 1 if (is_would_route and not is_unavail and not is_inelig) else 0
    if metric_name == "b5_ineligible_rate" and has_b5_signal:
        return True, 1 if is_inelig else 0

    if "available" in row and row["available"] is None:
        return False, 0

    errors.append(
        f"{label}: row lacks classifiable B5 shadow fields for {metric_name!r} "
        "(pass explicit --event-field for non-B5 schemas; silent field guessing is disabled)"
    )
    return False, 0


def _read_shadow_jsonl_file(path: Path, label: str) -> list[tuple[int, dict[str, Any]]]:
    raw_bytes = _read_regular_non_symlink_bytes(path, MAX_INPUT_BYTES, label)
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HardRejectionError(f"{label}: invalid UTF-8 in {path}: {exc}") from exc

    rows: list[tuple[int, dict[str, Any]]] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        if len(rows) >= MAX_JSONL_LINES:
            raise HardRejectionError(f"{label}: exceeds maximum {MAX_JSONL_LINES} JSONL rows")
        parsed = _loads_strict_json(line, f"{label}:{lineno}")
        if not isinstance(parsed, dict):
            raise HardRejectionError(f"{label}:{lineno}: expected JSON object per line")
        rows.append((lineno, parsed))

    if not rows:
        raise HardRejectionError(f"{label}: shadow JSONL file contains zero records")
    return rows


def collect_from_shadow_jsonl(
    *,
    input_path: Path | None,
    baseline_input_path: Path | None,
    observed_input_path: Path | None,
    split_at_arg: str | None,
    summary_id: str | None,
    metric_name: str | None,
    polarity: str | None,
    approved_by: str,
    model_family: str,
    task_class: str,
    selection_bias_notes: str | None,
    window_id_arg: str | None = None,
    baseline_start_arg: str | None = None,
    baseline_end_arg: str | None = None,
    window_start_arg: str | None = None,
    window_end_arg: str | None = None,
    observed_at_arg: str | None = None,
    event_field: str | None = None,
    positive_tokens: frozenset[str] | None = None,
    negative_tokens: frozenset[str] | None = None,
    pollard_record_id: str | None = None,
    insight_ref: str | None = None,
    not_before: datetime | None = None,
    not_after: datetime | None = None,
    adoption_observed_at: datetime | None = None,
    now_dt: datetime | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Read Clavain B5 / routing shadow JSONL and return a verified feedback summary."""
    errors: list[str] = []
    boundary_violation = False

    if not (isinstance(summary_id, str) and pv.ID_RE.fullmatch(summary_id)):
        errors.append(
            f"--summary-id: required valid ID for shadow-jsonl (type={type(summary_id).__name__})"
        )

    eff_metric = metric_name if metric_name is not None else "b5_unavailable_rate"
    eff_metric_ok = _check_required_clean_str(eff_metric, "--metric-name", errors)
    # P3-1: Never silently alias an unrecognized custom --metric-name to B5 unavailability.
    if event_field is None and eff_metric not in B5_SHADOW_PRESET_POLARITY:
        errors.append(
            f"shadow-jsonl: unrecognized --metric-name requires explicit --event-field "
            f"(known B5 presets: {', '.join(sorted(B5_SHADOW_PRESET_POLARITY))})"
        )
    eff_polarity = polarity or B5_SHADOW_PRESET_POLARITY.get(eff_metric)
    if eff_polarity not in POLARITIES:
        errors.append(
            f"--polarity: required ({sorted(POLARITIES)}) for shadow-jsonl metric"
        )

    # N8: Reject unsupported/conflicting window flags in shadow-jsonl.
    if baseline_end_arg is not None:
        errors.append(
            "shadow-jsonl: --baseline-end is not supported in shadow-jsonl mode "
            "(use --split-at in single-file mode or distinct files in two-file mode)"
        )

    two_file_mode = baseline_input_path is not None or observed_input_path is not None
    if input_path is not None and two_file_mode:
        errors.append("specify either --input with --split-at OR --baseline-input and --observed-input, not both")
    elif two_file_mode:
        if split_at_arg is not None:
            errors.append(
                "shadow-jsonl: --split-at is not supported in two-file mode "
                "(--baseline-input + --observed-input)"
            )
        if baseline_input_path is None or observed_input_path is None:
            errors.append("two-file shadow-jsonl mode requires both --baseline-input and --observed-input")
        else:
            # P3-2: Require distinct baseline and observed input files (path AND inode check).
            if _paths_collide(baseline_input_path, observed_input_path):
                errors.append(
                    "shadow-jsonl: --baseline-input and --observed-input must be distinct files "
                    "(same resolved path or underlying inode)"
                )
    elif input_path is None:
        errors.append("shadow-jsonl requires --input PATH (--split-at UTC) or --baseline-input + --observed-input")
    elif split_at_arg is None:
        errors.append("single-file shadow-jsonl mode requires --split-at <ISO8601-UTC>")

    split_dt: datetime | None = None
    if split_at_arg is not None:
        split_dt = _parse_strict_utc(split_at_arg, "--split-at", errors)
    b_start_dt: datetime | None = None
    if baseline_start_arg is not None:
        b_start_dt = _parse_strict_utc(baseline_start_arg, "--baseline-start", errors)
    w_start_dt: datetime | None = None
    if window_start_arg is not None:
        w_start_dt = _parse_strict_utc(window_start_arg, "--window-start", errors)
    w_end_dt: datetime | None = None
    if window_end_arg is not None:
        w_end_dt = _parse_strict_utc(window_end_arg, "--window-end", errors)
    obs_dt: datetime | None = None
    if observed_at_arg is not None:
        obs_dt = _parse_strict_utc(observed_at_arg, "--observed-at", errors)

    if b_start_dt is not None and split_dt is not None and b_start_dt >= split_dt:
        errors.append("shadow-jsonl: --baseline-start must be strictly earlier than --split-at")
    if split_dt is not None and w_start_dt is not None and w_start_dt < split_dt:
        errors.append("shadow-jsonl: --window-start cannot predate --split-at (overlapping windows)")
    if w_start_dt is not None and w_end_dt is not None and w_start_dt >= w_end_dt:
        errors.append("shadow-jsonl: --window-start must be strictly earlier than --window-end")

    if errors:
        raise HardRejectionError(errors)

    # Clavain executor-routing-shadow.jsonl carries cwd/prompt_file; never copy them to summary,
    # still scan every string for secrets and raw-trace keys.
    ignore_path_keys = frozenset({"cwd", "prompt_file"})

    baseline_rows: list[tuple[datetime, bool, int]] = []
    observed_rows: list[tuple[datetime, bool, int]] = []

    def process_file(path: Path, label: str, bucket: str) -> None:
        nonlocal boundary_violation
        parsed_rows = _read_shadow_jsonl_file(path, label)
        for lineno, row in parsed_rows:
            row_label = f"{label}:{lineno}"
            if _scan_payload_for_raw_traces_and_hygiene(
                row,
                row_label,
                errors,
                check_paths=True,
                check_emails=True,
                ignore_path_keys=ignore_path_keys,
            ):
                boundary_violation = True
            ts_dt = _extract_shadow_row_timestamp(row, row_label, errors)
            is_labeled, pos_val = _classify_b5_shadow_row(
                row,
                eff_metric,
                row_label,
                errors,
                polarity=eff_polarity,
                event_field=event_field,
                positive_tokens=positive_tokens,
                negative_tokens=negative_tokens,
            )
            if ts_dt is None:
                continue
            if bucket == "split":
                assert split_dt is not None
                if ts_dt < split_dt:
                    if b_start_dt is None or ts_dt >= b_start_dt:
                        baseline_rows.append((ts_dt, is_labeled, pos_val))
                else:
                    if (w_start_dt is None or ts_dt >= w_start_dt) and (
                        w_end_dt is None or ts_dt <= w_end_dt
                    ):
                        observed_rows.append((ts_dt, is_labeled, pos_val))
            elif bucket == "baseline":
                if split_dt is not None and ts_dt >= split_dt:
                    errors.append(
                        f"{row_label}: baseline timestamp {_format_utc(ts_dt)} >= --split-at {_format_utc(split_dt)}"
                    )
                elif b_start_dt is None or ts_dt >= b_start_dt:
                    baseline_rows.append((ts_dt, is_labeled, pos_val))
            else:
                if split_dt is not None and ts_dt < split_dt:
                    errors.append(
                        f"{row_label}: observed timestamp {_format_utc(ts_dt)} < --split-at {_format_utc(split_dt)}"
                    )
                elif (w_start_dt is None or ts_dt >= w_start_dt) and (
                    w_end_dt is None or ts_dt <= w_end_dt
                ):
                    observed_rows.append((ts_dt, is_labeled, pos_val))

    if two_file_mode:
        assert baseline_input_path is not None and observed_input_path is not None
        process_file(baseline_input_path, "--baseline-input", "baseline")
        process_file(observed_input_path, "--observed-input", "observed")
    else:
        assert input_path is not None
        process_file(input_path, "--input", "split")

    if errors:
        raise HardRejectionError(errors, boundary_violation=boundary_violation)

    b_total = len(baseline_rows)
    b_labeled = sum(1 for _, lab, _ in baseline_rows if lab)
    b_pos = sum(val for _, lab, val in baseline_rows if lab)
    o_total = len(observed_rows)
    o_labeled = sum(1 for _, lab, _ in observed_rows if lab)
    o_pos = sum(val for _, lab, val in observed_rows if lab)
    o_missing = o_total - o_labeled

    if b_labeled <= 0:
        raise HardRejectionError(
            "shadow-jsonl: baseline window has 0 labeled events; cannot compute baseline_rate"
        )

    baseline_rate = b_pos / b_labeled
    if o_total == 0:
        coverage_rate = 0.0
        missing_data_rate = 0.0
        observed_rate = baseline_rate
    elif o_labeled == 0:
        coverage_rate = 0.0
        missing_data_rate = 1.0
        observed_rate = baseline_rate
    else:
        coverage_rate = o_labeled / o_total
        missing_data_rate = o_missing / o_total
        observed_rate = o_pos / o_labeled

    # Derive observed alephspect_window
    eff_start = w_start_dt
    if eff_start is None:
        if split_dt is not None:
            eff_start = split_dt
        elif observed_rows:
            eff_start = min(ts for ts, _, _ in observed_rows)
        else:
            raise HardRejectionError(
                "shadow-jsonl: cannot derive alephspect_window.start_utc (no observed rows and no --split-at/--window-start)"
            )

    eff_end = w_end_dt
    if eff_end is None:
        if observed_rows:
            eff_end = max(ts for ts, _, _ in observed_rows)
        elif obs_dt is not None:
            eff_end = obs_dt
        else:
            raise HardRejectionError(
                "shadow-jsonl: cannot derive alephspect_window.end_utc (no observed rows and no --window-end/--observed-at)"
            )

    if eff_start >= eff_end:
        raise HardRejectionError(
            f"shadow-jsonl: alephspect_window.start_utc ({_format_utc(eff_start)}) must be strictly earlier than end_utc ({_format_utc(eff_end)})"
        )

    # P3-2: In two-file mode, enforce baseline_window.end_utc <= observed_window.start_utc.
    if two_file_mode:
        baseline_end_dt = max(ts for ts, _, _ in baseline_rows)
        if baseline_end_dt > eff_start:
            raise HardRejectionError(
                f"shadow-jsonl: two-file baseline window end ({_format_utc(baseline_end_dt)}) "
                f"postdates observed window start ({_format_utc(eff_start)}); "
                "baseline and observed windows must not overlap or be reversed"
            )
        if observed_rows:
            min_obs_dt = min(ts for ts, _, _ in observed_rows)
            if baseline_end_dt > min_obs_dt:
                raise HardRejectionError(
                    f"shadow-jsonl: two-file baseline window end ({_format_utc(baseline_end_dt)}) "
                    f"postdates earliest observed event ({_format_utc(min_obs_dt)}); "
                    "baseline and observed windows must not overlap or be reversed"
                )

    eff_gen = obs_dt if obs_dt is not None else eff_end
    eff_win_id = (
        window_id_arg
        if window_id_arg is not None
        else f"shadow-{eff_start.strftime('%Y%m%dT%H%M%SZ')}..{eff_end.strftime('%Y%m%dT%H%M%SZ')}"
    )
    eff_bias_notes = (
        selection_bias_notes
        if selection_bias_notes is not None
        else (
            f"Read-only Clavain shadow-jsonl aggregation for {eff_metric}; "
            f"baseline={b_labeled}/{b_total} labeled, observed={o_labeled}/{o_total} labeled; "
            "excludes unlogged or out-of-window sessions."
        )
    )

    assert summary_id is not None and eff_metric_ok is not None and eff_polarity is not None
    summary = _build_signed_summary(
        summary_id=summary_id,
        approved_by=approved_by,
        generated_at=_format_utc(eff_gen),
        window_id=eff_win_id,
        start_utc=_format_utc(eff_start),
        end_utc=_format_utc(eff_end),
        model_family=model_family,
        task_class=task_class,
        cohort_size=o_total,
        coverage_rate=coverage_rate,
        missing_data_rate=missing_data_rate,
        selection_bias_notes=eff_bias_notes,
        metric_name=eff_metric_ok,
        polarity=eff_polarity,
        baseline_rate=baseline_rate,
        observed_rate=observed_rate,
        pollard_record_id=pollard_record_id,
        insight_ref=insight_ref,
    )

    ok, val_errors, val_bv = validate_feedback_summary(
        summary,
        require_payload_sha256=True,
        observed_at_dt=obs_dt,
        not_before=not_before,
        not_after=not_after,
        adoption_observed_at=adoption_observed_at,
        now_dt=now_dt,
    )
    if not ok:
        raise HardRejectionError(val_errors, boundary_violation=boundary_violation or val_bv)

    counts = {
        "baseline_total": b_total,
        "baseline_labeled": b_labeled,
        "baseline_positive": b_pos,
        "observed_total": o_total,
        "observed_labeled": o_labeled,
        "observed_positive": o_pos,
        "observed_missing": o_missing,
    }
    return summary, counts


def _validate_sql_identifier(ident: str, flag_name: str, errors: list[str]) -> str | None:
    if not isinstance(ident, str) or SQL_IDENT_RE.fullmatch(ident) is None:
        errors.append(
            f"{flag_name}: invalid SQL identifier (must match ^[A-Za-z_][A-Za-z0-9_]*$)"
        )
        return None
    if ident.lower() in FORBIDDEN_RAW_FIELDS:
        errors.append(
            f"{flag_name}: boundary violation (forbidden raw-trace column/table {ident.lower()!r})"
        )
        return None
    return ident


def _check_sqlite_sidecars_clean(path: Path, label: str) -> None:
    """P2-2: Reject SQLite DB if sibling -wal or -journal has uncommitted bytes or is non-regular."""
    for suffix in ("-wal", "-journal"):
        sidecar = Path(f"{path}{suffix}")
        try:
            st = os.lstat(sidecar)
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise HardRejectionError(
                f"{label}: cannot inspect SQLite sidecar {sidecar.name}: {exc}"
            ) from exc
        if stat.S_ISLNK(st.st_mode):
            raise HardRejectionError(
                f"{label}: refusing SQLite database with symlink sidecar {sidecar.name}"
            )
        if not stat.S_ISREG(st.st_mode):
            raise HardRejectionError(
                f"{label}: refusing SQLite database with non-regular sidecar {sidecar.name}"
            )
        if st.st_size > 0:
            raise HardRejectionError(
                f"{label}: uncommitted SQLite {suffix} data exists ({sidecar.name}, {st.st_size} bytes); "
                "immutable=1 would ignore WAL/journal rows — checkpoint and close the DB cleanly first"
            )


def _open_sqlite_immutable_ro(path: Path, label: str) -> sqlite3.Connection:
    """Verify regular non-symlink <= 16 MiB SQLite3 file, clean WAL/journal, and TOCTOU-safe immutable RO open."""
    _validate_clean_path_arg(path, label)
    _check_sqlite_sidecars_clean(path, label)

    try:
        lst = os.lstat(path)
    except OSError as exc:
        raise HardRejectionError(f"{label}: cannot inspect SQLite file {path}: {exc}") from exc

    if stat.S_ISLNK(lst.st_mode):
        raise HardRejectionError(f"{label}: refusing symlink SQLite input: {path}")
    if stat.S_ISDIR(lst.st_mode):
        raise HardRejectionError(f"{label}: SQLite input is a directory: {path}")
    if not stat.S_ISREG(lst.st_mode):
        raise HardRejectionError(
            f"{label}: refusing non-regular SQLite input (FIFO/socket/device): {path}"
        )
    # N9: Reject hardlinked SQLite DBs because a sibling link may have an active -wal/-journal.
    if lst.st_nlink > 1:
        raise HardRejectionError(
            f"{label}: refusing hardlinked SQLite database (st_nlink={lst.st_nlink} > 1); "
            "a sibling hardlink may carry an uncommitted -wal/-journal sidecar invisible at this path"
        )
    if lst.st_size <= 0:
        raise HardRejectionError(f"{label}: SQLite file is empty: {path}")
    if lst.st_size > MAX_INPUT_BYTES:
        raise HardRejectionError(
            f"{label}: SQLite file size {lst.st_size} bytes exceeds maximum {MAX_INPUT_BYTES} bytes"
        )

    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = -1
    conn: sqlite3.Connection | None = None
    try:
        fd = os.open(str(path), flags)
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            raise HardRejectionError(
                f"{label}: refusing non-regular SQLite input (FIFO/socket/device): {path}"
            )
        if fst.st_nlink > 1:
            raise HardRejectionError(
                f"{label}: refusing hardlinked SQLite database (st_nlink={fst.st_nlink} > 1); "
                "a sibling hardlink may carry an uncommitted -wal/-journal sidecar invisible at this path"
            )
        if (fst.st_dev, fst.st_ino) != (lst.st_dev, lst.st_ino):
            raise HardRejectionError(
                f"{label}: SQLite input changed concurrently during open (TOCTOU detected)"
            )
        if fst.st_size <= 0 or fst.st_size > MAX_INPUT_BYTES:
            raise HardRejectionError(
                f"{label}: SQLite file size {fst.st_size} out of bounds (1..{MAX_INPUT_BYTES})"
            )
        if hasattr(os, "pread"):
            header = os.pread(fd, len(SQLITE_MAGIC_HEADER), 0)
        else:
            header = os.read(fd, len(SQLITE_MAGIC_HEADER))
            os.lseek(fd, 0, os.SEEK_SET)
        if header != SQLITE_MAGIC_HEADER:
            raise HardRejectionError(f"{label}: file is not a valid SQLite 3 database: {path}")

        # P3-6: Keep fd open across sqlite3.connect and prefer /proc/self/fd/<fd> when available
        # to eliminate path-swap races, then verify post-open lstat inode/dev/size & sidecars match.
        proc_fd_path = f"/proc/self/fd/{fd}"
        use_proc_fd = False
        try:
            proc_st = os.stat(proc_fd_path)
            if (proc_st.st_dev, proc_st.st_ino) == (fst.st_dev, fst.st_ino):
                use_proc_fd = True
        except OSError:
            use_proc_fd = False

        if use_proc_fd:
            uri = f"file:{proc_fd_path}?mode=ro&immutable=1"
        else:
            abs_path = os.path.abspath(str(path))
            quoted_path = urllib.parse.quote(abs_path, safe="/")
            uri = f"file:{quoted_path}?mode=ro&immutable=1"

        try:
            conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        except sqlite3.Error as exc:
            raise HardRejectionError(
                f"{label}: cannot open read-only immutable SQLite DB: {exc}"
            ) from exc

        # Post-open TOCTOU verification against the caller-supplied path and sidecars.
        try:
            post_lst = os.lstat(path)
        except OSError as exc:
            raise HardRejectionError(
                f"{label}: SQLite input vanished or became inaccessible during open (TOCTOU detected): {exc}"
            ) from exc
        if (
            not stat.S_ISREG(post_lst.st_mode)
            or post_lst.st_nlink > 1
            or (post_lst.st_dev, post_lst.st_ino) != (fst.st_dev, fst.st_ino)
            or post_lst.st_size != fst.st_size
        ):
            raise HardRejectionError(
                f"{label}: SQLite input changed concurrently during open (TOCTOU detected)"
            )
        _check_sqlite_sidecars_clean(path, label)

        try:
            conn.execute("PRAGMA query_only = ON;")
            allowed_actions = frozenset(
                {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION}
            )

            def _ro_authorizer(
                action: int,
                arg1: str | None,
                arg2: str | None,
                dbname: str | None,
                source: str | None,
            ) -> int:
                if action in allowed_actions:
                    return sqlite3.SQLITE_OK
                if action == sqlite3.SQLITE_PRAGMA and arg1 in ("table_info", "query_only"):
                    return sqlite3.SQLITE_OK
                return sqlite3.SQLITE_DENY

            conn.set_authorizer(_ro_authorizer)
        except sqlite3.Error as exc:
            raise HardRejectionError(
                f"{label}: cannot configure read-only immutable SQLite DB: {exc}"
            ) from exc

        opened_conn = conn
        conn = None
        return opened_conn
    except HardRejectionError:
        raise
    except OSError as exc:
        raise HardRejectionError(f"{label}: cannot open SQLite file {path}: {exc}") from exc
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


def collect_from_sqlite_events(
    *,
    input_path: Path,
    table: str,
    timestamp_col: str,
    outcome_col: str,
    filter_col: str | None,
    filter_value: str | None,
    split_at_arg: str | None,
    baseline_start_arg: str | None,
    baseline_end_arg: str | None,
    window_start_arg: str | None,
    window_end_arg: str | None,
    summary_id: str | None,
    metric_name: str | None,
    polarity: str | None,
    approved_by: str,
    model_family: str,
    task_class: str,
    selection_bias_notes: str | None,
    window_id_arg: str | None = None,
    observed_at_arg: str | None = None,
    positive_tokens: frozenset[str] | None = None,
    negative_tokens: frozenset[str] | None = None,
    pollard_record_id: str | None = None,
    insight_ref: str | None = None,
    not_before: datetime | None = None,
    not_after: datetime | None = None,
    adoption_observed_at: datetime | None = None,
    now_dt: datetime | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Query a read-only immutable SQLite DB with strict identifier validation."""
    errors: list[str] = []
    boundary_violation = False

    if not (isinstance(summary_id, str) and pv.ID_RE.fullmatch(summary_id)):
        errors.append(
            f"--summary-id: required valid ID for sqlite-events (type={type(summary_id).__name__})"
        )
    metric_ok = _check_required_clean_str(metric_name, "--metric-name", errors)
    if polarity not in POLARITIES:
        errors.append(
            f"--polarity: required ({sorted(POLARITIES)}) for sqlite-events (type={type(polarity).__name__})"
        )

    tbl = _validate_sql_identifier(table, "--table", errors)
    ts_col = _validate_sql_identifier(timestamp_col, "--timestamp-col", errors)
    out_col = _validate_sql_identifier(outcome_col, "--outcome-col", errors)
    flt_col: str | None = None
    if filter_col is not None or filter_value is not None:
        if filter_col is None or filter_value is None:
            errors.append("--filter-col and --filter-value must be supplied together")
        else:
            flt_col = _validate_sql_identifier(filter_col, "--filter-col", errors)
            _check_clean_unicode(filter_value, "--filter-value", errors)
            if _scan_text_for_hygiene(filter_value, "--filter-value", errors):
                boundary_violation = True

    if any("boundary violation" in e for e in errors):
        boundary_violation = True

    split_dt: datetime | None = None
    b_start_dt: datetime | None = None
    b_end_dt: datetime | None = None
    w_start_dt: datetime | None = None
    w_end_dt: datetime | None = None
    obs_dt: datetime | None = None

    if split_at_arg is not None:
        split_dt = _parse_strict_utc(split_at_arg, "--split-at", errors)
    if baseline_start_arg is not None:
        b_start_dt = _parse_strict_utc(baseline_start_arg, "--baseline-start", errors)
    if baseline_end_arg is not None:
        b_end_dt = _parse_strict_utc(baseline_end_arg, "--baseline-end", errors)
    if window_start_arg is not None:
        w_start_dt = _parse_strict_utc(window_start_arg, "--window-start", errors)
    if window_end_arg is not None:
        w_end_dt = _parse_strict_utc(window_end_arg, "--window-end", errors)
    if observed_at_arg is not None:
        obs_dt = _parse_strict_utc(observed_at_arg, "--observed-at", errors)

    if split_dt is None and (b_end_dt is None or w_start_dt is None):
        errors.append(
            "sqlite-events requires --split-at <UTC> or explicit --baseline-end and --window-start"
        )
    if split_dt is not None:
        if b_end_dt is not None and w_start_dt is not None and (
            split_dt != b_end_dt or split_dt != w_start_dt
        ):
            errors.append(
                "sqlite-events: --split-at conflicts with explicit --baseline-end and --window-start"
            )
        if b_end_dt is None:
            b_end_dt = split_dt
        if w_start_dt is None:
            w_start_dt = split_dt

    if b_start_dt is not None and b_end_dt is not None and b_start_dt >= b_end_dt:
        errors.append("sqlite-events: --baseline-start must be strictly earlier than baseline end")
    if b_end_dt is not None and w_start_dt is not None and b_end_dt > w_start_dt:
        errors.append("sqlite-events: --baseline-end cannot postdate --window-start (overlapping windows)")
    if w_start_dt is not None and w_end_dt is not None and w_start_dt >= w_end_dt:
        errors.append("sqlite-events: observed window start must be strictly earlier than end")

    if errors:
        raise HardRejectionError(errors, boundary_violation=boundary_violation)

    assert tbl is not None and ts_col is not None and out_col is not None
    assert b_end_dt is not None and w_start_dt is not None

    conn = _open_sqlite_immutable_ro(input_path, "--input")
    try:
        row_tbl = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?",
            (tbl,),
        ).fetchone()
        if row_tbl is None:
            raise HardRejectionError(
                f"sqlite-events: base table {tbl!r} not found in database (views/virtual tables excluded)"
            )
        col_rows = conn.execute(f'PRAGMA table_info("{tbl}")').fetchall()
        existing_cols = {str(r[1]) for r in col_rows}
        for col_name, flag_name in ((ts_col, "--timestamp-col"), (out_col, "--outcome-col")):
            if col_name not in existing_cols:
                raise HardRejectionError(
                    f"sqlite-events: column {col_name!r} ({flag_name}) not found in table {tbl!r}"
                )
        if flt_col is not None and flt_col not in existing_cols:
            raise HardRejectionError(
                f"sqlite-events: column {flt_col!r} (--filter-col) not found in table {tbl!r}"
            )

        params: list[Any] = []
        sql = f'SELECT "{ts_col}", "{out_col}" FROM "{tbl}"'
        if flt_col is not None:
            sql += f' WHERE "{flt_col}" = ?'
            params.append(filter_value)
        sql += " LIMIT ?"
        params.append(MAX_SQLITE_ROWS + 1)

        fetched = conn.execute(sql, tuple(params)).fetchall()
    except HardRejectionError:
        raise
    except sqlite3.Error as exc:
        raise HardRejectionError(f"sqlite-events: read-only query failed: {exc}") from exc
    finally:
        conn.close()

    if len(fetched) > MAX_SQLITE_ROWS:
        raise HardRejectionError(
            f"sqlite-events: query result exceeds maximum row cap ({MAX_SQLITE_ROWS})"
        )
    if not fetched:
        raise HardRejectionError(f"sqlite-events: table {tbl!r} returned zero rows")

    baseline_rows: list[tuple[datetime, bool, int]] = []
    observed_rows: list[tuple[datetime, bool, int]] = []

    for idx, (raw_ts, raw_out) in enumerate(fetched, 1):
        rlabel = f"sqlite.row[{idx}]"
        if isinstance(raw_ts, bytes) or isinstance(raw_out, bytes):
            errors.append(f"{rlabel}: binary BLOB values are not valid telemetry timestamps/outcomes")
            continue
        if isinstance(raw_ts, str):
            if _scan_text_for_hygiene(raw_ts, f"{rlabel}.{ts_col}", errors):
                boundary_violation = True
        if isinstance(raw_out, str):
            if _scan_text_for_hygiene(raw_out, f"{rlabel}.{out_col}", errors):
                boundary_violation = True
        ts_dt = _parse_event_timestamp(raw_ts, f"{rlabel}.{ts_col}", errors)
        is_labeled, pos_val = _classify_scalar_outcome(
            raw_out,
            f"{rlabel}.{out_col}",
            errors,
            field_name=out_col,
            polarity=polarity,
            positive_tokens=positive_tokens,
            negative_tokens=negative_tokens,
        )
        if ts_dt is None:
            continue

        in_baseline = (ts_dt < b_end_dt) and (b_start_dt is None or ts_dt >= b_start_dt)
        in_observed = (ts_dt >= w_start_dt) and (w_end_dt is None or ts_dt <= w_end_dt)
        if in_baseline:
            baseline_rows.append((ts_dt, is_labeled, pos_val))
        if in_observed:
            observed_rows.append((ts_dt, is_labeled, pos_val))

    if errors:
        raise HardRejectionError(errors, boundary_violation=boundary_violation)

    b_total = len(baseline_rows)
    b_labeled = sum(1 for _, lab, _ in baseline_rows if lab)
    b_pos = sum(val for _, lab, val in baseline_rows if lab)
    o_total = len(observed_rows)
    o_labeled = sum(1 for _, lab, _ in observed_rows if lab)
    o_pos = sum(val for _, lab, val in observed_rows if lab)
    o_missing = o_total - o_labeled

    if b_labeled <= 0:
        raise HardRejectionError(
            "sqlite-events: baseline window has 0 labeled events; cannot compute baseline_rate"
        )

    baseline_rate = b_pos / b_labeled
    if o_total == 0:
        coverage_rate = 0.0
        missing_data_rate = 0.0
        observed_rate = baseline_rate
    elif o_labeled == 0:
        coverage_rate = 0.0
        missing_data_rate = 1.0
        observed_rate = baseline_rate
    else:
        coverage_rate = o_labeled / o_total
        missing_data_rate = o_missing / o_total
        observed_rate = o_pos / o_labeled

    eff_start = w_start_dt
    eff_end = w_end_dt
    if eff_end is None:
        if observed_rows:
            eff_end = max(ts for ts, _, _ in observed_rows)
        elif obs_dt is not None:
            eff_end = obs_dt
        else:
            raise HardRejectionError(
                "sqlite-events: cannot derive alephspect_window.end_utc (no observed rows and no --window-end/--observed-at)"
            )
    if eff_start >= eff_end:
        raise HardRejectionError(
            f"sqlite-events: alephspect_window.start_utc ({_format_utc(eff_start)}) must be strictly earlier than end_utc ({_format_utc(eff_end)})"
        )

    eff_gen = obs_dt if obs_dt is not None else eff_end
    eff_win_id = (
        window_id_arg
        if window_id_arg is not None
        else f"sqlite-{tbl}-{eff_start.strftime('%Y%m%dT%H%M%SZ')}..{eff_end.strftime('%Y%m%dT%H%M%SZ')}"
    )
    eff_bias_notes = (
        selection_bias_notes
        if selection_bias_notes is not None
        else (
            f"Read-only immutable SQLite query over {tbl}.{out_col}; "
            f"baseline={b_labeled}/{b_total} labeled, observed={o_labeled}/{o_total} labeled; "
            "excludes rows outside declared baseline/observed windows."
        )
    )

    assert summary_id is not None and metric_ok is not None and polarity is not None
    summary = _build_signed_summary(
        summary_id=summary_id,
        approved_by=approved_by,
        generated_at=_format_utc(eff_gen),
        window_id=eff_win_id,
        start_utc=_format_utc(eff_start),
        end_utc=_format_utc(eff_end),
        model_family=model_family,
        task_class=task_class,
        cohort_size=o_total,
        coverage_rate=coverage_rate,
        missing_data_rate=missing_data_rate,
        selection_bias_notes=eff_bias_notes,
        metric_name=metric_ok,
        polarity=polarity,
        baseline_rate=baseline_rate,
        observed_rate=observed_rate,
        pollard_record_id=pollard_record_id,
        insight_ref=insight_ref,
    )

    ok, val_errors, val_bv = validate_feedback_summary(
        summary,
        require_payload_sha256=True,
        observed_at_dt=obs_dt,
        not_before=not_before,
        not_after=not_after,
        adoption_observed_at=adoption_observed_at,
        now_dt=now_dt,
    )
    if not ok:
        raise HardRejectionError(val_errors, boundary_violation=boundary_violation or val_bv)

    counts = {
        "baseline_total": b_total,
        "baseline_labeled": b_labeled,
        "baseline_positive": b_pos,
        "observed_total": o_total,
        "observed_labeled": o_labeled,
        "observed_positive": o_pos,
        "observed_missing": o_missing,
    }
    return summary, counts


def _parse_csv_tokens(raw: str | None, flag_name: str) -> frozenset[str] | None:
    if raw is None:
        return None
    errs: list[str] = []
    _check_clean_unicode(raw, flag_name, errs)
    if errs:
        raise HardRejectionError(errs)
    tokens = frozenset(tok.strip().lower() for tok in raw.split(",") if tok.strip())
    if not tokens:
        raise HardRejectionError(f"{flag_name}: must specify at least one non-empty token")
    return tokens


def _run_subprocess_json(cmd: list[str], label: str) -> tuple[int, dict[str, Any]]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=SUBPROCESS_TIMEOUT_SECS,
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeError, ValueError) as exc:
        raise HardRejectionError(f"{label}: subprocess failed: {exc}") from exc
    try:
        payload = json.loads(proc.stdout)
    except (ValueError, json.JSONDecodeError) as exc:
        detail = proc.stderr.strip() or proc.stdout.strip() or str(exc)
        raise HardRejectionError(f"{label}: failed to parse JSON output: {detail}") from exc
    if not isinstance(payload, dict):
        raise HardRejectionError(f"{label}: expected JSON object output")
    return proc.returncode, payload


def _compute_record_as_of(
    prev_as_of_raw: Any,
    observed_dt: datetime,
    explicit_as_of: str | None,
    *,
    now_dt: datetime | None = None,
) -> str:
    if explicit_as_of is not None:
        return explicit_as_of
    prev_dt = pv._parse_utc_rfc3339(prev_as_of_raw)
    ref_now = now_dt if now_dt is not None else _utc_now()
    candidate = max(observed_dt, ref_now)
    if prev_dt is not None and candidate <= prev_dt:
        candidate = prev_dt.replace(microsecond=0) + timedelta(seconds=1)
        if candidate <= prev_dt:
            candidate += timedelta(seconds=1)
    return _format_utc(candidate)


def _emit_json(payload: dict[str, Any], exit_code: int) -> int:
    print(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True, allow_nan=False))
    return exit_code


def build_parser() -> argparse.ArgumentParser:
    parser = _StrictArgumentParser(
        description=(
            "Deterministic, offline, read-only telemetry-to-outcome collector implementing "
            "pollard-skaffen-feedback/0.1 with direct closed-loop pollard_record.py piping."
        )
    )
    parser.add_argument(
        "--source-kind",
        required=True,
        choices=sorted(SOURCE_KINDS),
        help="Input telemetry source adapter",
    )
    parser.add_argument("--input", type=Path, default=None, help="Read-only input file path")
    parser.add_argument(
        "--baseline-input",
        type=Path,
        default=None,
        help="Baseline JSONL file for two-file shadow-jsonl mode",
    )
    parser.add_argument(
        "--observed-input",
        type=Path,
        default=None,
        help="Observed JSONL file for two-file shadow-jsonl mode",
    )

    # Windowing & timestamps
    parser.add_argument(
        "--split-at",
        default=None,
        help="Strict RFC 3339 UTC timestamp splitting baseline (< split) vs observed (>= split)",
    )
    parser.add_argument("--baseline-start", default=None, help="Optional UTC start of baseline window")
    parser.add_argument("--baseline-end", default=None, help="Optional UTC end of baseline window")
    parser.add_argument("--window-start", default=None, help="Optional UTC start of observed window")
    parser.add_argument("--window-end", default=None, help="Optional UTC end of observed window")
    parser.add_argument("--window-id", default=None, help="Optional alephspect_window.window_id")
    parser.add_argument(
        "--observed-at",
        default=None,
        help="Strict RFC 3339 UTC timestamp for outcome observation receipt",
    )
    parser.add_argument("--not-before", default=None, help="Optional lower UTC bound on observed_at")
    parser.add_argument("--not-after", default=None, help="Optional upper UTC bound on observed_at")
    parser.add_argument(
        "--now",
        default=None,
        help="Optional explicit RFC 3339 UTC reference clock for deterministic offline validation",
    )

    # Attribution & schema metadata
    parser.add_argument("--summary-id", default=None, help="Stable Alephspect summary_id")
    parser.add_argument("--metric-name", default=None, help="Concrete defect-escape / telemetry metric name")
    parser.add_argument(
        "--polarity",
        default=None,
        choices=sorted(POLARITIES),
        help="Metric polarity (lower_is_better or higher_is_better)",
    )
    parser.add_argument(
        "--approved-by",
        default=None,
        help="Accountable publishing role (default: alephspect-collector; never email or @handle)",
    )
    parser.add_argument("--model-family", default=None, help="Normalized model family label")
    parser.add_argument("--task-class", default=None, help="Stable Skaffen task taxonomy label")
    parser.add_argument(
        "--selection-bias-notes",
        default=None,
        help="Explicit cohort selection bias and censoring disclosure",
    )
    parser.add_argument("--pollard-record-id", default=None, help="Optional linked pollard/0.2 record id")
    parser.add_argument("--insight-ref", default=None, help="Optional Citadel/Beads/Autarch insight_ref")

    # SQLite & Shadow JSONL selectors
    parser.add_argument("--table", default="events", help="SQLite table name (^[A-Za-z_][A-Za-z0-9_]*$)")
    parser.add_argument(
        "--timestamp-col",
        default="created_at",
        help="SQLite timestamp column name (^[A-Za-z_][A-Za-z0-9_]*$)",
    )
    parser.add_argument(
        "--outcome-col",
        default="outcome",
        help="SQLite outcome column name (^[A-Za-z_][A-Za-z0-9_]*$)",
    )
    parser.add_argument("--filter-col", default=None, help="Optional SQLite equality filter column")
    parser.add_argument("--filter-value", default=None, help="Optional SQLite parameterized filter value")
    parser.add_argument("--event-field", default=None, help="Optional shadow-jsonl custom outcome field")
    parser.add_argument(
        "--positive-values",
        "--event-positive-values",
        dest="positive_values",
        default=None,
        help="Comma-separated positive outcome tokens for shadow-jsonl/sqlite-events",
    )
    parser.add_argument(
        "--negative-values",
        "--event-negative-values",
        dest="negative_values",
        default=None,
        help="Comma-separated negative outcome tokens for shadow-jsonl/sqlite-events",
    )

    # Section 5.2 statistical sufficiency & effect thresholds
    parser.add_argument(
        "--min-samples",
        type=int,
        default=DEFAULT_MIN_SAMPLES,
        help=f"Minimum observed cohort_size (default: {DEFAULT_MIN_SAMPLES}, floor: {SPEC_MIN_SAMPLES_FLOOR})",
    )
    parser.add_argument(
        "--min-baseline-samples",
        type=int,
        default=None,
        help="Minimum labeled baseline events when baseline count is known (default: --min-samples)",
    )
    parser.add_argument(
        "--min-coverage",
        type=float,
        default=DEFAULT_MIN_COVERAGE,
        help=f"Minimum coverage_rate (default: {DEFAULT_MIN_COVERAGE}, floor: {SPEC_MIN_COVERAGE_FLOOR})",
    )
    parser.add_argument(
        "--max-missing",
        type=float,
        default=DEFAULT_MAX_MISSING,
        help=f"Maximum missing_data_rate (default: {DEFAULT_MAX_MISSING}, ceiling: {SPEC_MAX_MISSING_CEILING})",
    )
    parser.add_argument(
        "--min-window-days",
        type=float,
        default=DEFAULT_MIN_WINDOW_DAYS,
        help=f"Minimum observation window in days (default: {DEFAULT_MIN_WINDOW_DAYS})",
    )
    parser.add_argument(
        "--min-effect",
        type=float,
        default=DEFAULT_MIN_EFFECT,
        help=f"Minimum |delta| required for helped/regressed vs neutral (default: {DEFAULT_MIN_EFFECT})",
    )

    # Outputs & closed-loop pipe into pollard_record.py
    parser.add_argument(
        "--out-summary",
        type=Path,
        default=None,
        help="Write verified canonical pollard-skaffen-feedback/0.1 JSON atomically",
    )
    parser.add_argument(
        "--visibility",
        default=None,
        choices=sorted(pv.VISIBILITY_VALUES),
        help="Visibility controlling --out-summary permissions (private -> 0600)",
    )
    parser.add_argument(
        "--apply-record",
        type=Path,
        default=None,
        help="Existing pollard/0.2 record to update via pollard_record.py record-outcome",
    )
    parser.add_argument(
        "--out-record",
        type=Path,
        default=None,
        help="Output path for updated pollard/0.2 record (must differ from --apply-record)",
    )
    parser.add_argument(
        "--in-place",
        action="store_true",
        help="Explicitly allow atomic in-place update of --apply-record (mutually exclusive with --out-record)",
    )
    parser.add_argument("--as-of", default=None, help="Optional explicit RFC 3339 UTC as_of for updated record")
    parser.add_argument(
        "--receipt-id",
        default=None,
        help="Optional explicit outcome receipt_id (default: digest-bound alephspect-outcome ID)",
    )
    parser.add_argument(
        "--authority",
        default=None,
        help="Optional accountable authority role recorded in collector output metadata",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Allow overwriting existing regular --out-summary / --out-record files (non-regular files always rejected)",
    )
    parser.add_argument(
        "--supersede",
        action="store_true",
        help="Forward --supersede to pollard_record.py record-outcome when replacing an existing outcome",
    )
    parser.add_argument("--sources-root", type=Path, default=None, help="Forwarded to pollard_record/validate")
    parser.add_argument("--brief-root", type=Path, default=None, help="Forwarded to pollard_record/validate")
    parser.add_argument("--git-root", type=Path, default=None, help="Forwarded to pollard_record/validate")
    parser.add_argument(
        "--git-repos",
        action="append",
        default=None,
        metavar="NAME=PATH",
        help="Repeatable NAME=PATH forwarded to pollard_record/validate",
    )
    parser.add_argument(
        "--require-verified-sources",
        action="store_true",
        help="Forward --require-verified-sources to pollard_record.py",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit strict JSON output (always enabled; flag accepted for CLI parity)",
    )
    return parser


def _validate_cli_thresholds_and_text(
    args: argparse.Namespace,
) -> tuple[datetime | None, datetime | None, datetime | None]:
    errors: list[str] = []
    boundary_violation = False

    if args.min_samples < SPEC_MIN_SAMPLES_FLOOR or args.min_samples > MAX_COUNT_INT:
        errors.append(
            f"--min-samples must be in [{SPEC_MIN_SAMPLES_FLOOR}, {MAX_COUNT_INT}] (section 5.2 floor: {SPEC_MIN_SAMPLES_FLOOR})"
        )
    if args.min_baseline_samples is not None and (
        args.min_baseline_samples < 1 or args.min_baseline_samples > MAX_COUNT_INT
    ):
        errors.append(f"--min-baseline-samples must be in [1, {MAX_COUNT_INT}]")
    min_cov_f = _safe_float(args.min_coverage)
    if min_cov_f is None or not (SPEC_MIN_COVERAGE_FLOOR <= min_cov_f <= 1.0):
        errors.append(
            f"--min-coverage must be finite in [{SPEC_MIN_COVERAGE_FLOOR}, 1.0]"
        )
    max_miss_f = _safe_float(args.max_missing)
    if max_miss_f is None or not (0.0 <= max_miss_f <= SPEC_MAX_MISSING_CEILING):
        errors.append(
            f"--max-missing must be finite in [0.0, {SPEC_MAX_MISSING_CEILING}]"
        )
    min_wd_f = _safe_float(args.min_window_days)
    if min_wd_f is None or not (0.0 <= min_wd_f <= MAX_WINDOW_DAYS):
        errors.append(
            f"--min-window-days must be finite in [0.0, {MAX_WINDOW_DAYS:g}]"
        )
    min_eff_f = _safe_float(args.min_effect)
    if min_eff_f is None or min_eff_f < 0.0:
        errors.append("--min-effect must be finite and >= 0.0")

    for flag, val in (
        ("--summary-id", args.summary_id),
        ("--metric-name", args.metric_name),
        ("--approved-by", args.approved_by),
        ("--model-family", args.model_family),
        ("--task-class", args.task_class),
        ("--selection-bias-notes", args.selection_bias_notes),
        ("--window-id", args.window_id),
        ("--pollard-record-id", args.pollard_record_id),
        ("--insight-ref", args.insight_ref),
        ("--receipt-id", args.receipt_id),
        ("--authority", args.authority),
        ("--as-of", args.as_of),
        ("--now", args.now),
        ("--event-field", args.event_field),
    ):
        if val is not None:
            _check_required_clean_str(val, flag, errors)
            if _scan_text_for_hygiene(val, flag, errors):
                boundary_violation = True

    if args.approved_by is not None and "@" in args.approved_by:
        errors.append("--approved-by: must name an accountable role, not a personal email or @handle")
        boundary_violation = True
    if args.authority is not None and "@" in args.authority:
        errors.append("--authority: must name an accountable role, not a personal email or @handle")
        boundary_violation = True
    if args.git_repos:
        for item in args.git_repos:
            _check_required_clean_str(item, "--git-repos", errors)

    not_before_dt: datetime | None = None
    not_after_dt: datetime | None = None
    now_dt: datetime | None = None
    if args.not_before is not None:
        not_before_dt = _parse_strict_utc(args.not_before, "--not-before", errors)
    if args.not_after is not None:
        not_after_dt = _parse_strict_utc(args.not_after, "--not-after", errors)
    if args.now is not None:
        now_dt = _parse_strict_utc(args.now, "--now", errors)
    if not_before_dt is not None and not_after_dt is not None and not_before_dt > not_after_dt:
        errors.append("--not-before cannot postdate --not-after")
    if args.as_of is not None:
        _parse_strict_utc(args.as_of, "--as-of", errors)

    if errors:
        raise HardRejectionError(errors, boundary_violation=boundary_violation)
    return not_before_dt, not_after_dt, now_dt


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        try:
            args = parser.parse_args(argv)
        except SystemExit as exc:
            # Preserve clean exit 0 for --help / -h.
            return int(exc.code) if isinstance(exc.code, int) else 0

        # Validate all path arguments up front before doing anything on disk.
        for label, p in (
            ("--input", args.input),
            ("--baseline-input", args.baseline_input),
            ("--observed-input", args.observed_input),
            ("--out-summary", args.out_summary),
            ("--apply-record", args.apply_record),
            ("--out-record", args.out_record),
            ("--sources-root", args.sources_root),
            ("--brief-root", args.brief_root),
            ("--git-root", args.git_root),
        ):
            _validate_clean_path_arg(p, label)

        not_before_dt, not_after_dt, now_dt = _validate_cli_thresholds_and_text(args)

        # Validate --apply-record / --out-record / --in-place / --out-summary path contracts up front.
        if args.apply_record is None and (args.out_record is not None or args.in_place):
            raise HardRejectionError("--out-record and --in-place require --apply-record")

        existing_summary_mode: int | None = None
        if args.out_summary is not None:
            existing_summary_mode = _check_safe_output_path(
                args.out_summary, allow_existing=args.force, label="--out-summary"
            )
            _check_parent_creatable(args.out_summary, "--out-summary")

        prev_record: dict[str, Any] | None = None
        prev_record_sha256: str | None = None
        prev_record_adoption_dt: datetime | None = None
        target_record_path: Path | None = None
        existing_record_mode: int | None = None

        if args.apply_record is not None:
            if args.in_place and args.out_record is not None:
                raise HardRejectionError("specify either --out-record or --in-place, not both")
            if not args.in_place and args.out_record is None:
                raise HardRejectionError(
                    "--apply-record requires a distinct --out-record PATH (or explicit --in-place)"
                )

            target_record_path = args.apply_record if args.in_place else args.out_record
            assert target_record_path is not None

            if not args.in_place:
                existing_record_mode = _check_safe_output_path(
                    target_record_path, allow_existing=args.force, label="--out-record"
                )
                _check_parent_creatable(target_record_path, "--out-record")
                if _paths_collide(args.apply_record, target_record_path):
                    raise HardRejectionError(
                        "--out-record must be distinct from --apply-record unless --in-place is explicitly set"
                    )
            else:
                # Ensure input record is a regular non-symlink file before in-place modification.
                existing_record_mode = _check_safe_output_path(
                    args.apply_record, allow_existing=True, label="--apply-record"
                )

            if args.out_summary is not None:
                if _paths_collide(args.out_summary, args.apply_record) or _paths_collide(
                    args.out_summary, target_record_path
                ):
                    raise HardRejectionError(
                        "--out-summary must not resolve to the same file as --apply-record or --out-record"
                    )

            # N7: Capture exact raw bytes & SHA-256 of --apply-record at load time to detect
            # concurrent modifications before committing --in-place.
            apply_raw = _read_regular_non_symlink_bytes(
                args.apply_record, MAX_INPUT_BYTES, "--apply-record"
            )
            prev_record_sha256 = hashlib.sha256(apply_raw).hexdigest()
            try:
                apply_text = apply_raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise HardRejectionError(
                    f"--apply-record: invalid UTF-8 in {args.apply_record}: {exc}"
                ) from exc
            loaded_rec = _loads_strict_json(apply_text, "--apply-record")
            if not isinstance(loaded_rec, dict):
                raise HardRejectionError("--apply-record: record must be a JSON object")
            prev_record = loaded_rec

            # Section 6.2 & P1-1: outcome recording requires a valid non-UNKNOWN adoption receipt
            # with status 'adopted' or 'modified', non-empty receipt_id/evidence_ref, and strict UTC observed_at.
            adopt = prev_record.get("adoption")
            if (
                adopt == "UNKNOWN"
                or not isinstance(adopt, dict)
                or adopt.get("status") not in ("adopted", "modified")
                or not pv._is_non_empty_str(adopt.get("receipt_id"))
                or not pv._is_non_empty_str(adopt.get("evidence_ref"))
            ):
                raise HardRejectionError(
                    "section 6.2 violation: --apply-record must hold a valid non-UNKNOWN adoption receipt "
                    "with status 'adopted' or 'modified', receipt_id, evidence_ref, and observed_at before recording an outcome"
                )
            prev_record_adoption_dt = pv._parse_utc_rfc3339(adopt.get("observed_at"))
            if prev_record_adoption_dt is None:
                raise HardRejectionError(
                    "--apply-record: adoption.observed_at is not a valid strict RFC 3339 UTC timestamp"
                )

            # Fail closed early before staging any files if prior outcome exists without --supersede.
            prev_outcome = prev_record.get("outcome")
            if prev_outcome not in (None, "UNKNOWN") and not args.supersede:
                raise HardRejectionError(
                    "refusing to overwrite existing outcome receipt on --apply-record without --supersede"
                )

        # N6: Ensure neither --out-summary nor --out-record/--apply-record target collides
        # (by resolved path OR inode) with ANY telemetry input file, even with --force!
        telemetry_inputs = (
            ("--input", args.input),
            ("--baseline-input", args.baseline_input),
            ("--observed-input", args.observed_input),
        )
        if args.out_summary is not None:
            for inp_label, inp_p in telemetry_inputs:
                if inp_p is not None and _paths_collide(args.out_summary, inp_p):
                    raise HardRejectionError(
                        f"--out-summary must not overwrite {inp_label}: {args.out_summary}"
                    )
        if target_record_path is not None:
            out_rec_label = "--apply-record" if args.in_place else "--out-record"
            for inp_label, inp_p in telemetry_inputs:
                if inp_p is not None and _paths_collide(target_record_path, inp_p):
                    raise HardRejectionError(
                        f"{out_rec_label} must not overwrite {inp_label}: {target_record_path}"
                    )

        # Tighten observed_at lower/upper bounds from applied record and --as-of.
        eff_not_before = not_before_dt
        if prev_record_adoption_dt is not None:
            if eff_not_before is None or prev_record_adoption_dt > eff_not_before:
                eff_not_before = prev_record_adoption_dt

        eff_not_after = not_after_dt
        if args.as_of is not None:
            as_of_dt = pv._parse_utc_rfc3339(args.as_of)
            if as_of_dt is not None and (eff_not_after is None or as_of_dt < eff_not_after):
                eff_not_after = as_of_dt

        positive_tokens = _parse_csv_tokens(args.positive_values, "--positive-values")
        negative_tokens = _parse_csv_tokens(args.negative_values, "--negative-values")
        if negative_tokens is not None and positive_tokens is None:
            raise HardRejectionError("--negative-values requires --positive-values")
        if positive_tokens is not None and negative_tokens is not None and (positive_tokens & negative_tokens):
            raise HardRejectionError("--positive-values and --negative-values must be disjoint")

        eff_approved_by = args.approved_by if args.approved_by is not None else "alephspect-collector"
        eff_model_family = args.model_family if args.model_family is not None else "unspecified"
        eff_task_class = args.task_class if args.task_class is not None else "telemetry-outcome"
        eff_pollard_rec_id = args.pollard_record_id
        if eff_pollard_rec_id is None and prev_record is not None and isinstance(prev_record.get("id"), str):
            eff_pollard_rec_id = prev_record["id"]

        # Dispatch source adapter (Stage 1: Section 5.1 validation happens strictly inside each adapter).
        if args.source_kind == "feedback-summary":
            if args.input is None:
                raise HardRejectionError("--source-kind feedback-summary requires --input PATH")
            # N8: Reject unsupported window/input flags for feedback-summary.
            for bad_flag, bad_val in (
                ("--split-at", args.split_at),
                ("--baseline-start", args.baseline_start),
                ("--baseline-end", args.baseline_end),
                ("--baseline-input", args.baseline_input),
                ("--observed-input", args.observed_input),
            ):
                if bad_val is not None:
                    raise HardRejectionError(
                        f"feedback-summary: {bad_flag} is not supported for --source-kind feedback-summary"
                    )
            obs_dt: datetime | None = None
            if args.observed_at is not None:
                obs_errs: list[str] = []
                obs_dt = _parse_strict_utc(args.observed_at, "--observed-at", obs_errs)
                if obs_errs:
                    raise HardRejectionError(obs_errs)
            summary, counts = collect_from_feedback_summary(
                args.input,
                observed_at_dt=obs_dt,
                window_id_arg=args.window_id,
                window_start_arg=args.window_start,
                window_end_arg=args.window_end,
                not_before=eff_not_before,
                not_after=eff_not_after,
                adoption_observed_at=prev_record_adoption_dt,
                now_dt=now_dt,
            )
        elif args.source_kind == "metrics-json":
            if args.input is None:
                raise HardRejectionError("--source-kind metrics-json requires --input PATH")
            # N8: Reject unsupported window/input flags for metrics-json.
            for bad_flag, bad_val in (
                ("--split-at", args.split_at),
                ("--baseline-start", args.baseline_start),
                ("--baseline-end", args.baseline_end),
                ("--baseline-input", args.baseline_input),
                ("--observed-input", args.observed_input),
            ):
                if bad_val is not None:
                    raise HardRejectionError(
                        f"metrics-json: {bad_flag} is not supported for --source-kind metrics-json"
                    )
            summary, counts = collect_from_metrics_json(
                args.input,
                summary_id_arg=args.summary_id,
                metric_name_arg=args.metric_name,
                polarity_arg=args.polarity,
                approved_by_arg=args.approved_by,
                model_family_arg=args.model_family,
                task_class_arg=args.task_class,
                selection_bias_notes_arg=args.selection_bias_notes,
                window_id_arg=args.window_id,
                window_start_arg=args.window_start,
                window_end_arg=args.window_end,
                observed_at_arg=args.observed_at,
                pollard_record_id_arg=eff_pollard_rec_id,
                insight_ref_arg=args.insight_ref,
                not_before=eff_not_before,
                not_after=eff_not_after,
                adoption_observed_at=prev_record_adoption_dt,
                now_dt=now_dt,
            )
        elif args.source_kind == "shadow-jsonl":
            summary, counts = collect_from_shadow_jsonl(
                input_path=args.input,
                baseline_input_path=args.baseline_input,
                observed_input_path=args.observed_input,
                split_at_arg=args.split_at,
                summary_id=args.summary_id,
                metric_name=args.metric_name,
                polarity=args.polarity,
                approved_by=eff_approved_by,
                model_family=eff_model_family,
                task_class=eff_task_class,
                selection_bias_notes=args.selection_bias_notes,
                window_id_arg=args.window_id,
                baseline_start_arg=args.baseline_start,
                baseline_end_arg=args.baseline_end,
                window_start_arg=args.window_start,
                window_end_arg=args.window_end,
                observed_at_arg=args.observed_at,
                event_field=args.event_field,
                positive_tokens=positive_tokens,
                negative_tokens=negative_tokens,
                pollard_record_id=eff_pollard_rec_id,
                insight_ref=args.insight_ref,
                not_before=eff_not_before,
                not_after=eff_not_after,
                adoption_observed_at=prev_record_adoption_dt,
                now_dt=now_dt,
            )
        elif args.source_kind == "sqlite-events":
            if args.input is None:
                raise HardRejectionError("--source-kind sqlite-events requires --input PATH")
            for bad_flag, bad_val in (
                ("--baseline-input", args.baseline_input),
                ("--observed-input", args.observed_input),
            ):
                if bad_val is not None:
                    raise HardRejectionError(
                        f"sqlite-events: {bad_flag} is not supported for --source-kind sqlite-events"
                    )
            summary, counts = collect_from_sqlite_events(
                input_path=args.input,
                table=args.table,
                timestamp_col=args.timestamp_col,
                outcome_col=args.outcome_col,
                filter_col=args.filter_col,
                filter_value=args.filter_value,
                split_at_arg=args.split_at,
                baseline_start_arg=args.baseline_start,
                baseline_end_arg=args.baseline_end,
                window_start_arg=args.window_start,
                window_end_arg=args.window_end,
                summary_id=args.summary_id,
                metric_name=args.metric_name,
                polarity=args.polarity,
                approved_by=eff_approved_by,
                model_family=eff_model_family,
                task_class=eff_task_class,
                selection_bias_notes=args.selection_bias_notes,
                window_id_arg=args.window_id,
                observed_at_arg=args.observed_at,
                positive_tokens=positive_tokens,
                negative_tokens=negative_tokens,
                pollard_record_id=eff_pollard_rec_id,
                insight_ref=args.insight_ref,
                not_before=eff_not_before,
                not_after=eff_not_after,
                adoption_observed_at=prev_record_adoption_dt,
                now_dt=now_dt,
            )
        else:
            raise HardRejectionError(f"unsupported --source-kind: {args.source_kind!r}")

        # Verify summary -> applied record linkage if pollard_record_id is declared.
        if prev_record is not None:
            sum_prid = summary.get("pollard_record_id")
            rec_id = prev_record.get("id")
            if sum_prid is not None and rec_id is not None and sum_prid != rec_id:
                raise HardRejectionError(
                    f"summary pollard_record_id ({sum_prid!r}) does not match --apply-record id ({rec_id!r})"
                )

        # Defense-in-depth temporal boundary checks (P1-1 & P3-5) before classification or any writes.
        observed_at_str = args.observed_at if args.observed_at is not None else str(summary["generated_at"])
        observed_dt = pv._parse_utc_rfc3339(observed_at_str)
        if observed_dt is None:
            raise HardRejectionError("invalid observed_at timestamp")
        win_obj = summary["alephspect_window"]
        win_start_dt = pv._parse_utc_rfc3339(win_obj["start_utc"])
        win_end_dt = pv._parse_utc_rfc3339(win_obj["end_utc"])
        if win_start_dt is None or win_end_dt is None:
            raise HardRejectionError("invalid alephspect_window bounds")
        if win_end_dt > observed_dt:
            raise HardRejectionError(
                f"alephspect_window.end_utc ({_format_utc(win_end_dt)}) cannot postdate observed_at ({_format_utc(observed_dt)})"
            )
        if prev_record_adoption_dt is not None and win_start_dt < prev_record_adoption_dt:
            raise HardRejectionError(
                f"alephspect_window.start_utc ({_format_utc(win_start_dt)}) predates adoption.observed_at "
                f"({_format_utc(prev_record_adoption_dt)}); only post-adoption outcomes are valid"
            )
        ref_now = now_dt if now_dt is not None else _utc_now()
        max_future_dt = ref_now + timedelta(seconds=MAX_FUTURE_CLOCK_SKEW_SECS)
        if observed_dt > max_future_dt or win_end_dt > max_future_dt:
            raise HardRejectionError(
                f"observation timestamp exceeds reference UTC clock ({_format_utc(ref_now)}) by more than {MAX_FUTURE_CLOCK_SKEW_SECS}s"
            )

        # Stage 2: Section 5.2 statistical sufficiency & outcome classification.
        classification = evaluate_sufficiency_and_classify(
            summary,
            min_samples=args.min_samples,
            min_baseline_samples=args.min_baseline_samples,
            baseline_samples=counts.get("baseline_labeled"),
            min_coverage=args.min_coverage,
            max_missing=args.max_missing,
            min_window_days=args.min_window_days,
            min_effect=args.min_effect,
        )

        summary_id = str(summary["summary_id"])
        payload_sha = str(summary["payload_sha256"])
        evidence_ref = canonical_evidence_ref(summary_id)
        receipt_id = (
            args.receipt_id if args.receipt_id is not None else default_receipt_id(summary_id, payload_sha)
        )
        eff_authority = args.authority if args.authority is not None else str(summary["approved_by"])

        # P2-3 & N4 & N7: Transactional two-phase staging & commit so an unwritable --out-summary
        # NEVER mutates --apply-record / --in-place, a failed record commit atomically restores any
        # --force-overwritten --out-summary, and concurrent edits to --apply-record fail closed.
        staged_summary_tmp: Path | None = None
        summary_backup_tmp: Path | None = None
        created_summary_dirs: list[Path] = []
        summary_committed = False
        stage_rec_dir: Path | None = None
        staged_record_path: Path | None = None
        created_record_dirs: list[Path] = []
        record_committed = False
        record_apply_report: dict[str, Any] | None = None
        out_summary_str: str | None = None
        rec_payload: dict[str, Any] = {}
        val_payload: dict[str, Any] = {}

        try:
            # Phase 1a: Stage --out-summary FIRST (verifying directory creatability & writeability
            # BEFORE invoking pollard_record.py).
            if args.out_summary is not None:
                eff_vis = args.visibility
                if eff_vis is None:
                    eff_vis = (
                        str(prev_record.get("visibility"))
                        if (
                            prev_record is not None
                            and prev_record.get("visibility") in pv.VISIBILITY_VALUES
                        )
                        else "internal"
                    )
                summary_mode = _resolve_write_mode(existing_summary_mode, visibility=eff_vis)
                serialized_summary = (
                    json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=True, allow_nan=False)
                    + "\n"
                )
                staged_summary_tmp, created_summary_dirs = _stage_temp_text(
                    args.out_summary, serialized_summary, mode=summary_mode
                )

            # Phase 1b: Stage record update into a private 0700 temp dir inside target_record_path.parent
            # via pollard_record.py --out (NEVER mutating --apply-record directly!), then verify with
            # pollard_validate.py --previous.
            if args.apply_record is not None:
                assert prev_record is not None and target_record_path is not None
                as_of_str = _compute_record_as_of(
                    prev_record.get("as_of"), observed_dt, args.as_of, now_dt=now_dt
                )
                created_record_dirs = _mkdir_tracking(target_record_path.parent)
                stage_rec_dir = Path(
                    tempfile.mkdtemp(
                        dir=str(target_record_path.parent),
                        prefix=".pollard-stage-",
                    )
                )
                staged_record_path = stage_rec_dir / target_record_path.name

                rec_cmd: list[str] = [
                    sys.executable,
                    str(RECORD_SCRIPT),
                    "record-outcome",
                    str(args.apply_record),
                    "--status",
                    classification["status"],
                    "--receipt-id",
                    receipt_id,
                    "--evidence-ref",
                    evidence_ref,
                    "--observed-at",
                    observed_at_str,
                    "--as-of",
                    as_of_str,
                    "--out",
                    str(staged_record_path),
                    "--json",
                ]
                if args.supersede:
                    rec_cmd.append("--supersede")
                if args.insight_ref is not None:
                    rec_cmd.extend(["--insight-ref", args.insight_ref])
                if args.sources_root is not None:
                    rec_cmd.extend(["--sources-root", str(args.sources_root)])
                if args.brief_root is not None:
                    rec_cmd.extend(["--brief-root", str(args.brief_root)])
                if args.git_root is not None:
                    rec_cmd.extend(["--git-root", str(args.git_root)])
                for item in args.git_repos or ():
                    rec_cmd.extend(["--git-repos", item])
                if args.require_verified_sources:
                    rec_cmd.append("--require-verified-sources")

                rec_rc, rec_payload = _run_subprocess_json(
                    rec_cmd, "pollard_record.py record-outcome"
                )
                if rec_rc != 0 or not rec_payload.get("ok"):
                    rec_errs = list(rec_payload.get("errors", []))
                    if not rec_errs and rec_payload.get("error"):
                        rec_errs.append(str(rec_payload["error"]))
                    raise HardRejectionError(
                        rec_errs or ["pollard_record.py record-outcome rejected outcome receipt"]
                    )

                val_cmd: list[str] = [
                    sys.executable,
                    str(VALIDATOR_SCRIPT),
                    str(staged_record_path),
                    "--previous",
                    str(args.apply_record),
                    "--json",
                ]
                if args.sources_root is not None:
                    val_cmd.extend(["--sources-root", str(args.sources_root)])
                if args.brief_root is not None:
                    val_cmd.extend(["--brief-root", str(args.brief_root)])
                if args.git_root is not None:
                    val_cmd.extend(["--git-root", str(args.git_root)])
                for item in args.git_repos or ():
                    val_cmd.extend(["--git-repos", item])

                val_rc, val_payload = _run_subprocess_json(
                    val_cmd, "pollard_validate.py --previous"
                )
                if val_rc != 0 or not val_payload.get("ok"):
                    val_errs = list(val_payload.get("errors", []))
                    raise HardRejectionError(
                        val_errs or ["pollard_validate.py --previous failed on emitted record"]
                    )

                if args.in_place and existing_record_mode is not None:
                    rec_mode = existing_record_mode
                else:
                    rec_vis = (
                        str(prev_record.get("visibility"))
                        if prev_record.get("visibility") in pv.VISIBILITY_VALUES
                        else "internal"
                    )
                    rec_mode = _resolve_write_mode(existing_record_mode, visibility=rec_vis)
                os.chmod(staged_record_path, rec_mode)

            # Phase 2: Re-verify both target paths (and live --in-place record SHA-256) before
            # either commit, back up any existing --out-summary under --force (N4), then commit
            # --out-summary FIRST and target record SECOND (re-verifying --in-place SHA-256
            # immediately prior to record replacement for N7).
            phase2_summary_mode: int | None = None
            if args.out_summary is not None:
                phase2_summary_mode = _check_safe_output_path(
                    args.out_summary, allow_existing=args.force, label="--out-summary"
                )
            if args.apply_record is not None:
                assert target_record_path is not None
                _check_safe_output_path(
                    target_record_path,
                    allow_existing=bool(args.in_place or args.force),
                    label="--apply-record" if args.in_place else "--out-record",
                )
                if args.in_place and prev_record_sha256 is not None:
                    _verify_in_place_record_unchanged(args.apply_record, prev_record_sha256)

            if args.out_summary is not None:
                assert staged_summary_tmp is not None
                if phase2_summary_mode is not None:
                    summary_backup_tmp = _backup_existing_regular_file(
                        args.out_summary, "--out-summary"
                    )
                os.replace(staged_summary_tmp, args.out_summary)
                staged_summary_tmp = None
                summary_committed = True
                out_summary_str = str(args.out_summary)

            if args.apply_record is not None:
                assert target_record_path is not None and staged_record_path is not None
                if args.in_place and prev_record_sha256 is not None:
                    _verify_in_place_record_unchanged(args.apply_record, prev_record_sha256)
                os.replace(staged_record_path, target_record_path)
                staged_record_path = None
                record_committed = True
                rec_payload["record_path"] = str(target_record_path)
                record_apply_report = {
                    "ok": True,
                    "source_record_path": str(args.apply_record),
                    "out_record_path": str(target_record_path),
                    "in_place": bool(args.in_place),
                    "record_result": rec_payload,
                    "validation": val_payload,
                }
        except BaseException:
            if summary_committed and not record_committed and args.out_summary is not None:
                if summary_backup_tmp is not None:
                    try:
                        os.replace(summary_backup_tmp, args.out_summary)
                        summary_backup_tmp = None
                    except OSError:
                        pass
                elif existing_summary_mode is None:
                    try:
                        args.out_summary.unlink(missing_ok=True)
                    except OSError:
                        pass
                summary_committed = False
            raise
        finally:
            # Remove all staged/backup temp files and temp stage dir FIRST before rmdir'ing
            # newly created parent directories (handles shared parent dir cleanly).
            if summary_backup_tmp is not None:
                try:
                    summary_backup_tmp.unlink(missing_ok=True)
                except OSError:
                    pass
            if staged_summary_tmp is not None:
                try:
                    staged_summary_tmp.unlink(missing_ok=True)
                except OSError:
                    pass
            if staged_record_path is not None:
                try:
                    staged_record_path.unlink(missing_ok=True)
                except OSError:
                    pass
            if stage_rec_dir is not None:
                try:
                    stage_rec_dir.rmdir()
                except OSError:
                    pass
            if not record_committed:
                for d in reversed(created_record_dirs):
                    try:
                        d.rmdir()
                    except OSError:
                        pass
            if not summary_committed:
                for d in reversed(created_summary_dirs):
                    try:
                        d.rmdir()
                    except OSError:
                        pass

        result: dict[str, Any] = {
            "ok": True,
            "rejected": False,
            "source_kind": args.source_kind,
            "summary": summary,
            "payload_sha256": payload_sha,
            "evidence_ref": evidence_ref,
            "classification": classification,
            "outcome": {
                "status": classification["status"],
                "receipt_id": receipt_id,
                "observed_at": observed_at_str,
                "evidence_ref": evidence_ref,
                "payload_sha256": payload_sha,
            },
            "authority": eff_authority,
            "counts": counts,
            "out_summary_path": out_summary_str,
            "record_apply": record_apply_report,
        }
        return _emit_json(result, 0)

    except HardRejectionError as exc:
        return _emit_json(
            {
                "ok": False,
                "rejected": True,
                "stage": "5.1-hard-rejection",
                "boundary_violation": bool(exc.boundary_violation),
                "error_count": exc.error_count,
                "errors": exc.errors,
            },
            1,
        )
    except (
        pv.StrictJSONError,
        sqlite3.Error,
        OSError,
        UnicodeError,
        ValueError,
        OverflowError,
        ArithmeticError,
        TypeError,
        RecursionError,
        RuntimeError,
        subprocess.TimeoutExpired,
    ) as exc:
        return _emit_json(
            {
                "ok": False,
                "rejected": True,
                "stage": "5.1-hard-rejection",
                "boundary_violation": False,
                "error_count": 1,
                "errors": [_redact_error_text(f"{type(exc).__name__}: {exc}")],
            },
            1,
        )


if __name__ == "__main__":
    raise SystemExit(main())
