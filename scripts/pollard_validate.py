#!/usr/bin/env python3
"""Offline, deterministic, read-only validator for pollard/0.1 and pollard/0.2 records.

Zero model calls, zero network access, zero filesystem writes, and zero numeric
convergence scoring. See docs/spec/contracts/pollard-0.1.md and
docs/spec/contracts/pollard-0.2.md for the contracts.
"""
from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import unicodedata
from datetime import date, datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

SCHEMA_VERSION = "pollard/0.1"
SCHEMA_VERSION_0_1 = "pollard/0.1"
SCHEMA_VERSION_0_2 = "pollard/0.2"
SUPPORTED_SCHEMA_VERSIONS = frozenset({SCHEMA_VERSION_0_1, SCHEMA_VERSION_0_2})

_UNSET = object()

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
SOURCE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
GIT_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
GIT_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
# Bound line numbers to 1..9 digits (<= 999,999,999) to prevent oversized int parsing.
POINTER_RE = re.compile(
    r"^([A-Za-z0-9][A-Za-z0-9._:-]{0,63})@L?([1-9][0-9]{0,8})(?:-L?([1-9][0-9]{0,8}))?$"
)
EXTERNAL_URI_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")
RFC3339_UTC_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|\+00:00)$"
)
ISO_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")

INLINE_CODE_RE = re.compile(r"`[^`]*`")
HTML_ENTITY_RE = re.compile(
    r"&(?:#[0-9]{1,7}|#x[0-9a-fA-F]{1,6}|[A-Za-z][A-Za-z0-9]{1,31});"
)
ABBREV_RE = re.compile(
    r"(?:"
    r"(?i:\bet\s+al\.)"
    r"|(?i:\b(?:e\.g|i\.e|a\.m|p\.m)\.)"
    r"|\bU\.S\.(?:A\.)?"
    r"|\bU\.K\."
    r"|(?i:\b(?:Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.)"
    r"|(?i:\b(?:Corp|Inc|Ltd|Sec|Art|Fig|Eq|vs|cf|approx|est|Dr|Mr|Mrs|Ms|Prof|St)\.)"
    r"|(?i:\bno\.)(?=\s*\d)"
    r"|(?i:\betc\.)(?=\s+[a-z0-9,(]|[\)\]]\s+[a-z])"
    r")"
)
MULTI_SENTENCE_RE = re.compile(r"""[.!?]["'\)\]\u201d\u2019]*\s+\S""")
EMBEDDED_SHA256_RE = re.compile(r"[0-9a-fA-F]{64}")
MAX_ATOMIC_CLAIM_CHARS = 280
GIT_SUBPROCESS_TIMEOUT_SECS = 15
MAX_GIT_BLOB_BYTES = 16 * 1024 * 1024  # 16 MiB hard cap
MAX_SOURCE_FILE_BYTES = MAX_GIT_BLOB_BYTES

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
TOP_LEVEL_ALLOWED_0_1 = TOP_LEVEL_REQUIRED | frozenset(
    {"insight_ref", "positions", "status_changes"}
)
TOP_LEVEL_ALLOWED_0_2 = TOP_LEVEL_ALLOWED_0_1 | frozenset(
    {"brief_ref", "sources_root", "next_checks"}
)
TOP_LEVEL_ALLOWED = TOP_LEVEL_ALLOWED_0_1

SOURCE_ALLOWED_0_1 = frozenset(
    {"id", "uri", "version", "sha256", "assessment", "snapshot_path", "origin_id"}
)
SOURCE_ALLOWED_0_2 = SOURCE_ALLOWED_0_1 | frozenset({"git_repo", "git_path"})
SOURCE_ALLOWED = SOURCE_ALLOWED_0_1

CLAIM_ALLOWED_0_1 = frozenset(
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
CLAIM_ALLOWED_0_2 = frozenset(
    {
        "id",
        "statement",
        "kind",
        "supports",
        "evidence_kind",
        "counter",
        "limits",
        "reviewers",
    }
)
CLAIM_ALLOWED = CLAIM_ALLOWED_0_1
CLAIM_REMOVED_0_2 = {
    "confidence": "removed in pollard/0.2; use limits[] and next_checks[] instead"
}

COUNTER_ALLOWED_0_1 = frozenset(
    {"id", "summary", "status", "author", "model_family", "source_ref"}
)
COUNTER_ALLOWED_0_2 = COUNTER_ALLOWED_0_1 | frozenset({"check"})
COUNTER_ALLOWED = COUNTER_ALLOWED_0_1

POSITION_ALLOWED = frozenset(
    {"id", "author", "stance", "prediction", "test", "model_family"}
)
RECOMMENDATION_ALLOWED = frozenset({"id", "summary", "claim_ids"})
DECISION_ALLOWED = frozenset({"receipt_id", "decided_at", "status", "authority"})
EXPERIMENT_ALLOWED_0_1 = frozenset({"prediction", "falsifier", "owner", "status"})
EXPERIMENT_ALLOWED_0_2 = EXPERIMENT_ALLOWED_0_1 | frozenset({"check_by"})
EXPERIMENT_ALLOWED = EXPERIMENT_ALLOWED_0_1
NEXT_CHECK_ALLOWED = frozenset({"id", "description", "owner", "cost"})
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


class SymlinkPathError(OSError):
    """Raised when a path or any parent component is a symbolic link."""


def _lstat_is_symlink(name: str, *, dir_fd: int | None = None) -> bool:
    try:
        st = os.lstat(name, dir_fd=dir_fd) if dir_fd is not None else os.lstat(name)
    except OSError:
        return False
    return stat.S_ISLNK(st.st_mode)


def _open_path_no_symlinks(
    path: Path, *, want_dir: bool | None = None
) -> tuple[int, os.stat_result]:
    """Open path component-by-component with O_NOFOLLOW; reject symlinks at any component."""
    o_dir = getattr(os, "O_DIRECTORY", 0)
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    o_cloexec = getattr(os, "O_CLOEXEC", 0)
    o_nonblock = getattr(os, "O_NONBLOCK", 0)

    if path.is_absolute():
        cur_fd = os.open("/", os.O_RDONLY | o_dir | o_cloexec)
        parts = [part for part in path.parts[1:] if part and part != "."]
    else:
        cur_fd = os.open(".", os.O_RDONLY | o_dir | o_cloexec)
        parts = [part for part in path.parts if part and part != "."]

    try:
        if not parts:
            fst = os.fstat(cur_fd)
            if want_dir is False:
                raise OSError(errno.EISDIR, "is a directory", str(path))
            fd = cur_fd
            cur_fd = -1
            return fd, fst

        for part in parts[:-1]:
            if _lstat_is_symlink(part, dir_fd=cur_fd):
                raise SymlinkPathError(
                    errno.ELOOP, f"symlink component rejected: {path}"
                )
            try:
                next_fd = os.open(
                    part,
                    os.O_RDONLY | o_dir | o_nofollow | o_cloexec,
                    dir_fd=cur_fd,
                )
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.EMLINK, errno.ENOTDIR) and _lstat_is_symlink(
                    part, dir_fd=cur_fd
                ):
                    raise SymlinkPathError(
                        errno.ELOOP, f"symlink component rejected: {path}"
                    ) from exc
                raise
            os.close(cur_fd)
            cur_fd = next_fd

        final = parts[-1]
        st = os.lstat(final, dir_fd=cur_fd)
        if stat.S_ISLNK(st.st_mode):
            raise SymlinkPathError(errno.ELOOP, f"symlink rejected: {path}")

        is_dir = stat.S_ISDIR(st.st_mode)
        if want_dir is True or (want_dir is None and is_dir):
            flags = os.O_RDONLY | o_dir | o_nofollow | o_cloexec
        else:
            flags = os.O_RDONLY | o_nonblock | o_nofollow | o_cloexec

        try:
            final_fd = os.open(final, flags, dir_fd=cur_fd)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.EMLINK) or _lstat_is_symlink(
                final, dir_fd=cur_fd
            ):
                raise SymlinkPathError(
                    errno.ELOOP, f"symlink rejected: {path}"
                ) from exc
            raise

        try:
            fst = os.fstat(final_fd)
            if stat.S_ISLNK(fst.st_mode):
                raise SymlinkPathError(errno.ELOOP, f"symlink rejected: {path}")
            if want_dir is True and not stat.S_ISDIR(fst.st_mode):
                raise OSError(errno.ENOTDIR, f"not a directory: {path}")
            if want_dir is False and not stat.S_ISREG(fst.st_mode):
                raise OSError(f"not a regular file: {path}")
        except BaseException:
            os.close(final_fd)
            raise
        return final_fd, fst
    finally:
        if cur_fd >= 0:
            try:
                os.close(cur_fd)
            except OSError:
                pass


def _read_regular_file_nonblocking(
    path: Path, max_bytes: int, *, reject_symlinks: bool = False
) -> bytes:
    """Read a regular file up to max_bytes without blocking on FIFOs/devices/sockets."""
    if reject_symlinks:
        fd, fst = _open_path_no_symlinks(path, want_dir=False)
    else:
        st = os.stat(path)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(f"not a regular file: {path}")
        if st.st_size > max_bytes:
            raise ValueError(
                f"file {path} size {st.st_size} bytes exceeds maximum {max_bytes} bytes"
            )
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(str(path), flags)
        fst = None
    try:
        if fst is None:
            fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            raise OSError(f"not a regular file: {path}")
        if fst.st_size > max_bytes:
            raise ValueError(
                f"file {path} size {fst.st_size} bytes exceeds maximum {max_bytes} bytes"
            )
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            raw_bytes = fh.read(max_bytes + 1)
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
    if len(raw_bytes) > max_bytes:
        raise ValueError(
            f"file {path} exceeds maximum {max_bytes} bytes"
        )
    return raw_bytes


def load_strict_json(path: Path, *, reject_symlinks: bool = False) -> Any:
    """Read UTF-8 JSON fail-closed: rejects FIFOs/non-regular files, duplicate keys, NaN, huge ints, deep recursion."""
    try:
        raw_bytes = _read_regular_file_nonblocking(
            path, MAX_SOURCE_FILE_BYTES, reject_symlinks=reject_symlinks
        )
    except SymlinkPathError:
        raise
    except ValueError as exc:
        raise StrictJSONError(f"JSON {exc}") from exc
    except OSError as exc:
        raise StrictJSONError(f"cannot read regular JSON file {path}: {exc}") from exc
    raw = raw_bytes.decode("utf-8")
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


def _strip_cf(text: str) -> str:
    """Remove Unicode Cf (format) characters such as ZWSP, BOM, and word joiners."""
    return "".join(ch for ch in text if unicodedata.category(ch) != "Cf")


def _normalize_origin_id(raw_oid: Any) -> str | None:
    """Return Unicode-Cf-stripped, trimmed origin_id or None if empty/non-string."""
    if not _is_non_empty_str(raw_oid):
        return None
    return _strip_cf(raw_oid).strip()


def _is_non_empty_str(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    return any(
        not ch.isspace() and unicodedata.category(ch) != "Cf"
        for ch in value
    )


def _str_in(value: Any, allowed: frozenset[str]) -> bool:
    return isinstance(value, str) and value in allowed


def _has_forbidden_path_chars(text: str) -> bool:
    return "\x00" in text or any(0xD800 <= ord(ch) <= 0xDFFF for ch in text)


def _has_control_chars(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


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


def _parse_utc_rfc3339_ns(value: Any) -> tuple[datetime, int] | None:
    """Parse strict UTC RFC3339 preserving full 1..9-digit fractional-second precision."""
    parsed = _parse_utc_rfc3339(value)
    if parsed is None:
        return None
    assert isinstance(value, str)
    whole = parsed.replace(microsecond=0)
    dot = value.find(".")
    if dot == -1:
        return (whole, 0)
    end = value.find("Z", dot)
    if end == -1:
        end = value.find("+", dot)
    frac = value[dot + 1 : end]
    return (whole, int(frac.ljust(9, "0")))


def _is_utc_iso8601(value: Any) -> bool:
    return _parse_utc_rfc3339(value) is not None


def _parse_iso_date(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    if ISO_DATE_RE.fullmatch(value) is None:
        return None
    try:
        return date(int(value[0:4]), int(value[5:7]), int(value[8:10]))
    except ValueError:
        return None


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
    *,
    removed_fields: dict[str, str] | None = None,
) -> None:
    for key in sorted(obj.keys()):
        if key in FORBIDDEN_KEYS:
            errors.append(
                f"{path}.{key}: forbidden field {key!r} (no merged consensus or numeric scores)"
            )
        elif removed_fields and key in removed_fields:
            errors.append(
                f"{path}.{key}: unknown/removed field {key!r} ({removed_fields[key]})"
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


def _validate_relative_path(
    value: Any,
    label: str,
    errors: list[str],
    *,
    allow_dot: bool = False,
) -> str | None:
    """Validate a strictly relative POSIX path (no absolute, .., backslash, URI, or control chars)."""
    if not _is_non_empty_str(value):
        errors.append(f"{label}: must be a non-empty relative path string")
        return None
    if _has_forbidden_path_chars(value) or _has_control_chars(value):
        errors.append(
            f"{label}: path contains NUL byte, control char, or invalid Unicode surrogate"
        )
        return None
    if EXTERNAL_URI_RE.match(value):
        errors.append(f"{label}: external URI not allowed; expected a relative path")
        return None
    if "\\" in value:
        errors.append(f"{label}: backslash not allowed in relative path {value!r}")
        return None
    p = Path(value)
    pp = PurePosixPath(value)
    if p.is_absolute() or pp.is_absolute():
        errors.append(f"{label}: absolute path {value!r} rejected")
        return None
    if ".." in p.parts or ".." in pp.parts:
        errors.append(f"{label}: parent traversal '..' rejected in {value!r}")
        return None
    if not allow_dot and value.strip() in (".", "./"):
        errors.append(f"{label}: path must reference a file, not {value!r}")
        return None
    return value


def _resolve_contained_path(
    rel_path: str,
    root: Path,
    label: str,
    root_label: str,
    errors: list[str],
    *,
    expect_dir: bool,
) -> Path | None:
    """Resolve rel_path strictly inside root without symlink escape."""
    try:
        root_resolved = root.resolve(strict=True)
        resolved = (root_resolved / Path(rel_path)).resolve(strict=True)
    except FileNotFoundError:
        kind = "directory" if expect_dir else "file"
        errors.append(f"{label}: {kind} not found: {rel_path!r}")
        return None
    except (OSError, ValueError, RuntimeError, UnicodeError) as exc:
        errors.append(f"{label}: cannot resolve {rel_path!r}: {exc}")
        return None

    if not resolved.is_relative_to(root_resolved):
        errors.append(f"{label}: path escapes {root_label}: {rel_path!r}")
        return None

    try:
        if expect_dir:
            if not os.path.isdir(resolved):
                errors.append(f"{label}: resolved path is not a directory: {rel_path!r}")
                return None
        else:
            if not os.path.isfile(resolved):
                errors.append(f"{label}: resolved path is not a regular file: {rel_path!r}")
                return None
    except (OSError, ValueError) as exc:
        errors.append(f"{label}: cannot inspect {rel_path!r}: {exc}")
        return None
    return resolved


def _read_bounded_bytes(
    resolved: Path,
    max_bytes: int,
    label: str,
    rel_desc: str,
    errors: list[str],
) -> bytes | None:
    """Read a regular file fail-closed without blocking on FIFOs/devices up to max_bytes."""
    try:
        st = os.stat(resolved)
    except (OSError, ValueError, RuntimeError) as exc:
        errors.append(f"{label}: cannot stat {rel_desc!r}: {exc}")
        return None
    if not stat.S_ISREG(st.st_mode):
        errors.append(f"{label}: resolved path is not a regular file: {rel_desc!r}")
        return None
    if st.st_size > max_bytes:
        errors.append(
            f"{label}: file {rel_desc!r} size {st.st_size} bytes exceeds maximum {max_bytes} bytes"
        )
        return None
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    fd = -1
    try:
        fd = os.open(str(resolved), flags)
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            errors.append(f"{label}: resolved path is not a regular file: {rel_desc!r}")
            return None
        if fst.st_size > max_bytes:
            errors.append(
                f"{label}: file {rel_desc!r} size {fst.st_size} bytes exceeds maximum {max_bytes} bytes"
            )
            return None
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            raw = fh.read(max_bytes + 1)
    except (OSError, ValueError, RuntimeError) as exc:
        errors.append(f"{label}: cannot read {rel_desc!r}: {exc}")
        return None
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
    if len(raw) > max_bytes:
        errors.append(
            f"{label}: file {rel_desc!r} exceeds maximum {max_bytes} bytes"
        )
        return None
    return raw


def _verify_brief_file(
    brief_ref: str,
    root: Path,
    root_label: str,
    errors: list[str],
) -> bool:
    """Verify brief_ref resolves strictly within root to a bounded non-empty UTF-8 file."""
    resolved = _resolve_contained_path(
        brief_ref,
        root,
        "root.brief_ref",
        root_label,
        errors,
        expect_dir=False,
    )
    if resolved is None:
        return False
    raw = _read_bounded_bytes(
        resolved, MAX_SOURCE_FILE_BYTES, "root.brief_ref", brief_ref, errors
    )
    if raw is None:
        return False
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        errors.append(f"root.brief_ref: brief file is not valid UTF-8: {exc}")
        return False
    if not _is_non_empty_str(text):
        errors.append(f"root.brief_ref: brief file is empty: {brief_ref!r}")
        return False
    return True


def _validate_git_repo_name(value: Any, label: str, errors: list[str]) -> str | None:
    if not _is_non_empty_str(value):
        errors.append(f"{label}: required non-empty git repository name")
        return None
    if _has_forbidden_path_chars(value) or _has_control_chars(value):
        errors.append(f"{label}: contains forbidden control/surrogate characters")
        return None
    if (
        GIT_REPO_RE.fullmatch(value) is None
        or value.endswith("/")
        or "//" in value
        or ".." in PurePosixPath(value).parts
        or "." in PurePosixPath(value).parts
    ):
        errors.append(
            f"{label}: invalid git_repo {value!r} (expected safe repo identifier without '.'/'..' or leading/trailing '/')"
        )
        return None
    return value


def _validate_git_path(value: Any, label: str, errors: list[str]) -> str | None:
    if not _is_non_empty_str(value):
        errors.append(f"{label}: required non-empty repository-relative git_path")
        return None
    if _has_forbidden_path_chars(value) or _has_control_chars(value):
        errors.append(
            f"{label}: path contains NUL byte, control char, or invalid Unicode surrogate"
        )
        return None
    if EXTERNAL_URI_RE.match(value):
        errors.append(f"{label}: external URI not allowed in git_path {value!r}")
        return None
    if (
        "\\" in value
        or value.startswith("/")
        or value.endswith("/")
        or "//" in value
        or Path(value).is_absolute()
    ):
        errors.append(
            f"{label}: git_path {value!r} must be a canonical relative POSIX path"
        )
        return None
    segments = value.split("/")
    if any(seg in ("", ".", "..") for seg in segments):
        errors.append(
            f"{label}: git_path {value!r} must not contain empty, '.', or '..' path segments"
        )
        return None
    return value


def _check_atomic_claim_statement(statement: str) -> list[str]:
    """Detect bundled multi-fact claim statements deterministically (pollard/0.2 warning)."""
    s = statement.strip()
    reasons: list[str] = []
    if len(s) > MAX_ATOMIC_CLAIM_CHARS:
        reasons.append(f"exceeds {MAX_ATOMIC_CLAIM_CHARS} chars ({len(s)})")
    if "\n" in s:
        reasons.append("multiple lines")
    masked = INLINE_CODE_RE.sub("CODE", s)
    masked_no_entities = HTML_ENTITY_RE.sub("ENT", masked)
    if ";" in masked_no_entities:
        reasons.append("semicolon-chained clauses")
    masked_sent = ABBREV_RE.sub("ABBR", masked_no_entities).replace("...", "ELLIPSIS")
    if MULTI_SENTENCE_RE.search(masked_sent):
        reasons.append("multiple sentences")
    return reasons


def _resolve_source_file(
    source: dict[str, Any],
    sources_root: Path,
    source_path_label: str,
    errors: list[str],
    *,
    root_label: str = "--sources-root",
) -> tuple[bytes, int] | None:
    """Resolve and verify a pinned source strictly within sources_root."""
    rel_candidate = source.get("snapshot_path")
    if rel_candidate is None:
        uri = source.get("uri")
        if not _is_non_empty_str(uri):
            errors.append(f"{source_path_label}: missing or invalid uri for {root_label}")
            return None
        if EXTERNAL_URI_RE.match(uri):
            errors.append(
                f"{source_path_label}: external URI requires local snapshot_path under {root_label}"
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
                f"{source_path_label}: absolute path {rel_candidate!r} rejected under {root_label}"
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
            f"{source_path_label}: path escapes {root_label}: {rel_candidate!r}"
        )
        return None

    raw_bytes = _read_bounded_bytes(
        resolved, MAX_SOURCE_FILE_BYTES, source_path_label, rel_candidate, errors
    )
    if raw_bytes is None:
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


def _build_hardened_git_env(ceiling_dir: Path) -> dict[str, str]:
    """Build an isolated, offline, non-executing git environment.

    Strips all inherited GIT_* variables so GIT_DIR/GIT_OBJECT_DIRECTORY/
    GIT_ALTERNATE_OBJECT_DIRECTORIES/etc. cannot spoof objects or redirect repos,
    disables partial-clone lazy fetching and all transport protocols, ignores
    refs/replace substitutions, enforces safe.bareRepository=explicit, and
    disables core.fsmonitor.
    """
    git_env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    git_env.update(
        {
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CEILING_DIRECTORIES": str(ceiling_dir),
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_ALLOW_PROTOCOL": "",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "safe.bareRepository",
            "GIT_CONFIG_VALUE_0": "explicit",
            "GIT_CONFIG_KEY_1": "core.fsmonitor",
            "GIT_CONFIG_VALUE_1": "false",
        }
    )
    return git_env


MAX_GIT_POINTER_FILE_BYTES = 64 * 1024  # 64 KiB cap for .git / commondir / alternates files
MAX_GIT_ALTERNATES_DEPTH = 8
UNICODE_LINE_SEPARATORS = frozenset({"\x85", "\u2028", "\u2029"})


def _has_unicode_line_separators(text: str) -> bool:
    return any(ch in UNICODE_LINE_SEPARATORS for ch in text)


def _extract_single_git_pointer_line(
    text: str,
    *,
    file_desc: str,
    repo_name: str,
    label: str,
    errors: list[str],
) -> str | None:
    """Require exactly one line (optional single trailing LF/CRLF) without embedded newlines or trailing payload."""
    if text.endswith("\r\n"):
        body = text[:-2]
    elif text.endswith("\n"):
        body = text[:-1]
    else:
        body = text
    if (
        not body
        or "\n" in body
        or "\r" in body
        or _has_unicode_line_separators(body)
    ):
        errors.append(
            f"{label}: {file_desc} for {repo_name!r} must contain exactly one line without embedded newlines or trailing payload"
        )
        return None
    return body


def _validate_git_objects_containment(
    objects_path: Path,
    git_root_resolved: Path,
    repo_name: str,
    label: str,
    errors: list[str],
    *,
    visited_objects: set[Path],
    depth: int = 0,
) -> bool:
    """Verify git objects dir, info/pack subdirs, and objects/info/alternates stay strictly within --git-root."""
    if depth > MAX_GIT_ALTERNATES_DEPTH:
        errors.append(
            f"{label}: objects/info/alternates nesting exceeds maximum depth ({MAX_GIT_ALTERNATES_DEPTH}) for {repo_name!r}"
        )
        return False

    try:
        os.lstat(objects_path)
    except FileNotFoundError:
        return True
    except OSError as exc:
        errors.append(
            f"{label}: cannot inspect git objects for {repo_name!r}: {exc}"
        )
        return False

    try:
        resolved_objects = objects_path.resolve(strict=True)
    except (FileNotFoundError, OSError, ValueError, RuntimeError) as exc:
        errors.append(
            f"{label}: cannot resolve git objects for {repo_name!r}: {exc}"
        )
        return False
    if not resolved_objects.is_relative_to(git_root_resolved):
        errors.append(
            f"{label}: git objects path escapes --git-root for {repo_name!r}"
        )
        return False
    if not os.path.isdir(resolved_objects):
        errors.append(
            f"{label}: git objects path is not a directory for {repo_name!r}"
        )
        return False

    if resolved_objects in visited_objects:
        return True
    visited_objects.add(resolved_objects)

    for subdir_name in ("pack", "info"):
        sub_path = resolved_objects / subdir_name
        try:
            os.lstat(sub_path)
        except FileNotFoundError:
            continue
        except OSError as exc:
            errors.append(
                f"{label}: cannot inspect objects/{subdir_name} for {repo_name!r}: {exc}"
            )
            return False
        try:
            resolved_sub = sub_path.resolve(strict=True)
        except (FileNotFoundError, OSError, ValueError, RuntimeError) as exc:
            errors.append(
                f"{label}: cannot resolve objects/{subdir_name} for {repo_name!r}: {exc}"
            )
            return False
        if not resolved_sub.is_relative_to(git_root_resolved):
            errors.append(
                f"{label}: objects/{subdir_name} escapes --git-root for {repo_name!r}"
            )
            return False
        if not os.path.isdir(resolved_sub):
            errors.append(
                f"{label}: objects/{subdir_name} is not a directory for {repo_name!r}"
            )
            return False

    alternates_file = resolved_objects / "info" / "alternates"
    try:
        alt_st = os.lstat(alternates_file)
    except FileNotFoundError:
        return True
    except OSError as exc:
        errors.append(
            f"{label}: cannot inspect objects/info/alternates for {repo_name!r}: {exc}"
        )
        return False

    alt_target = alternates_file
    if stat.S_ISLNK(alt_st.st_mode):
        try:
            alt_target = alternates_file.resolve(strict=True)
        except (FileNotFoundError, OSError, ValueError, RuntimeError) as exc:
            errors.append(
                f"{label}: cannot resolve objects/info/alternates symlink for {repo_name!r}: {exc}"
            )
            return False
        if not alt_target.is_relative_to(git_root_resolved):
            errors.append(
                f"{label}: objects/info/alternates symlink escapes --git-root for {repo_name!r}"
            )
            return False

    raw_alt = _read_bounded_bytes(
        alt_target,
        MAX_GIT_POINTER_FILE_BYTES,
        label,
        f"{repo_name}/objects/info/alternates",
        errors,
    )
    if raw_alt is None:
        return False
    try:
        alt_text = raw_alt.decode("utf-8")
    except UnicodeDecodeError as exc:
        errors.append(
            f"{label}: objects/info/alternates for {repo_name!r} is not valid UTF-8: {exc}"
        )
        return False

    for raw_line in alt_text.split("\n"):
        line = raw_line[:-1] if raw_line.endswith("\r") else raw_line
        if not line or line.startswith("#"):
            continue
        if (
            line.startswith('"')
            or _has_forbidden_path_chars(line)
            or _has_control_chars(line)
            or _has_unicode_line_separators(line)
        ):
            errors.append(
                f"{label}: objects/info/alternates contains disallowed or quoted entry {line!r} for {repo_name!r}"
            )
            return False
        alt_p = Path(line)
        candidate_alt = alt_p if alt_p.is_absolute() else (resolved_objects / alt_p)
        try:
            resolved_alt = candidate_alt.resolve(strict=True)
        except (FileNotFoundError, OSError, ValueError, RuntimeError) as exc:
            errors.append(
                f"{label}: cannot resolve objects/info/alternates entry {line!r} for {repo_name!r}: {exc}"
            )
            return False
        if not resolved_alt.is_relative_to(git_root_resolved):
            errors.append(
                f"{label}: objects/info/alternates entry {line!r} escapes --git-root for {repo_name!r}"
            )
            return False
        if not os.path.isdir(resolved_alt):
            errors.append(
                f"{label}: objects/info/alternates entry {line!r} is not a directory for {repo_name!r}"
            )
            return False
        if not _validate_git_objects_containment(
            resolved_alt,
            git_root_resolved,
            repo_name,
            label,
            errors,
            visited_objects=visited_objects,
            depth=depth + 1,
        ):
            return False

    return True


def _validate_gitdir_containment(
    resolved_gitdir: Path,
    git_root_resolved: Path,
    repo_name: str,
    label: str,
    errors: list[str],
) -> bool:
    """Verify gitdir, any commondir target, objects/, and objects/info/alternates stay within --git-root."""
    visited_dirs: set[Path] = set()
    visited_objects: set[Path] = set()
    queue: list[Path] = [resolved_gitdir]

    while queue:
        cur_dir = queue.pop(0)
        if cur_dir in visited_dirs:
            continue
        if len(visited_dirs) >= MAX_GIT_ALTERNATES_DEPTH:
            errors.append(
                f"{label}: commondir chain exceeds maximum depth for {repo_name!r}"
            )
            return False
        visited_dirs.add(cur_dir)

        if not _validate_git_objects_containment(
            cur_dir / "objects",
            git_root_resolved,
            repo_name,
            label,
            errors,
            visited_objects=visited_objects,
        ):
            return False

        commondir_file = cur_dir / "commondir"
        try:
            cd_st = os.lstat(commondir_file)
        except FileNotFoundError:
            continue
        except OSError as exc:
            errors.append(
                f"{label}: cannot inspect gitdir commondir for {repo_name!r}: {exc}"
            )
            return False

        cd_target = commondir_file
        if stat.S_ISLNK(cd_st.st_mode):
            try:
                cd_target = commondir_file.resolve(strict=True)
            except (FileNotFoundError, OSError, ValueError, RuntimeError) as exc:
                errors.append(
                    f"{label}: cannot resolve commondir symlink for {repo_name!r}: {exc}"
                )
                return False
            if not cd_target.is_relative_to(git_root_resolved):
                errors.append(
                    f"{label}: gitdir commondir symlink escapes --git-root for {repo_name!r}"
                )
                return False

        raw_cd = _read_bounded_bytes(
            cd_target,
            MAX_GIT_POINTER_FILE_BYTES,
            label,
            f"{repo_name}/.git/commondir",
            errors,
        )
        if raw_cd is None:
            return False
        try:
            cd_text = raw_cd.decode("utf-8")
        except UnicodeDecodeError as exc:
            errors.append(
                f"{label}: commondir for {repo_name!r} is not valid UTF-8: {exc}"
            )
            return False
        cd_line = _extract_single_git_pointer_line(
            cd_text,
            file_desc="commondir file",
            repo_name=repo_name,
            label=label,
            errors=errors,
        )
        if cd_line is None:
            return False
        cd_clean = cd_line.strip()
        if (
            not cd_clean
            or cd_clean != cd_line
            or _has_forbidden_path_chars(cd_clean)
            or _has_control_chars(cd_clean)
        ):
            errors.append(
                f"{label}: commondir path is invalid for {repo_name!r}"
            )
            return False
        cd_p = Path(cd_clean)
        candidate_cd = cd_p if cd_p.is_absolute() else (cur_dir / cd_p)
        try:
            resolved_cd = candidate_cd.resolve(strict=True)
        except (FileNotFoundError, OSError, ValueError, RuntimeError) as exc:
            errors.append(
                f"{label}: cannot resolve gitdir commondir {cd_clean!r} for {repo_name!r}: {exc}"
            )
            return False
        if not resolved_cd.is_relative_to(git_root_resolved):
            errors.append(
                f"{label}: gitdir commondir {cd_clean!r} escapes --git-root for {repo_name!r}"
            )
            return False
        if not os.path.isdir(resolved_cd):
            errors.append(
                f"{label}: gitdir commondir {cd_clean!r} is not a directory for {repo_name!r}"
            )
            return False
        queue.append(resolved_cd)

    return True


def _validate_git_root_marker(
    repo_dir: Path,
    git_root: Path,
    repo_name: str,
    label: str,
    errors: list[str],
) -> bool:
    """Verify repo_dir/.git under --git-root stays strictly contained within --git-root.

    Rejects missing .git (bare/embedded repos), unreadable .git, non-dir/non-regular .git
    (FIFOs/sockets/devices), escaping .git symlinks, multi-line or malformed `.git` gitdir
    files, escaping `commondir` files (in real `.git` dirs, symlinked `.git` dirs, or
    worktree gitdirs), escaping `objects` symlinks, and escaping `objects/info/alternates`.
    """
    git_marker = repo_dir / ".git"
    try:
        marker_st = os.lstat(git_marker)
    except FileNotFoundError:
        errors.append(
            f"{label}: {repo_name!r} under --git-root is not a non-bare git worktree root (missing .git; embedded/bare repositories are rejected)"
        )
        return False
    except OSError as exc:
        errors.append(
            f"{label}: cannot access .git for {repo_name!r} under --git-root: {exc}"
        )
        return False

    try:
        git_root_resolved = git_root.resolve(strict=True)
    except (OSError, ValueError, RuntimeError) as exc:
        errors.append(f"{label}: cannot resolve --git-root: {exc}")
        return False

    effective_marker = git_marker
    effective_st = marker_st
    if stat.S_ISLNK(marker_st.st_mode):
        try:
            resolved_marker = git_marker.resolve(strict=True)
        except (OSError, ValueError, RuntimeError) as exc:
            errors.append(f"{label}: cannot resolve .git for {repo_name!r}: {exc}")
            return False
        if not resolved_marker.is_relative_to(git_root_resolved):
            errors.append(
                f"{label}: .git symlink escapes --git-root for {repo_name!r}"
            )
            return False
        try:
            effective_st = os.stat(resolved_marker)
        except OSError as exc:
            errors.append(f"{label}: cannot inspect .git target for {repo_name!r}: {exc}")
            return False
        effective_marker = resolved_marker

    if stat.S_ISDIR(effective_st.st_mode):
        try:
            resolved_gitdir = effective_marker.resolve(strict=True)
        except (FileNotFoundError, OSError, ValueError, RuntimeError) as exc:
            errors.append(f"{label}: cannot resolve .git for {repo_name!r}: {exc}")
            return False
        if not resolved_gitdir.is_relative_to(git_root_resolved):
            errors.append(
                f"{label}: .git directory escapes --git-root for {repo_name!r}"
            )
            return False
        return _validate_gitdir_containment(
            resolved_gitdir, git_root_resolved, repo_name, label, errors
        )

    if not stat.S_ISREG(effective_st.st_mode):
        errors.append(
            f"{label}: .git for {repo_name!r} under --git-root is neither a directory nor a regular gitdir file"
        )
        return False

    raw = _read_bounded_bytes(
        effective_marker, MAX_GIT_POINTER_FILE_BYTES, label, f"{repo_name}/.git", errors
    )
    if raw is None:
        return False
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        errors.append(f"{label}: .git file for {repo_name!r} is not valid UTF-8: {exc}")
        return False
    single_line = _extract_single_git_pointer_line(
        text,
        file_desc=".git file",
        repo_name=repo_name,
        label=label,
        errors=errors,
    )
    if single_line is None:
        return False
    if not single_line.startswith("gitdir:"):
        errors.append(
            f"{label}: .git file for {repo_name!r} is missing a valid 'gitdir:' directive"
        )
        return False
    after_prefix = single_line[len("gitdir:") :]
    raw_gitdir = after_prefix.lstrip(" ")
    if (
        not raw_gitdir
        or raw_gitdir != raw_gitdir.rstrip()
        or _has_forbidden_path_chars(raw_gitdir)
        or _has_control_chars(raw_gitdir)
    ):
        errors.append(
            f"{label}: .git gitdir path is empty or contains forbidden characters for {repo_name!r}"
        )
        return False
    gitdir_p = Path(raw_gitdir)
    candidate_gitdir = gitdir_p if gitdir_p.is_absolute() else (repo_dir / gitdir_p)
    try:
        resolved_gitdir = candidate_gitdir.resolve(strict=True)
    except (FileNotFoundError, OSError, ValueError, RuntimeError) as exc:
        errors.append(
            f"{label}: cannot resolve .git gitdir {raw_gitdir!r} for {repo_name!r}: {exc}"
        )
        return False
    if not resolved_gitdir.is_relative_to(git_root_resolved):
        errors.append(
            f"{label}: .git gitdir {raw_gitdir!r} escapes --git-root for {repo_name!r}"
        )
        return False
    if not os.path.isdir(resolved_gitdir):
        errors.append(
            f"{label}: .git gitdir {raw_gitdir!r} is not a directory for {repo_name!r}"
        )
        return False

    return _validate_gitdir_containment(
        resolved_gitdir, git_root_resolved, repo_name, label, errors
    )


def _resolve_git_source(
    source: dict[str, Any],
    git_repos: dict[str, Path] | None,
    git_root: Path | None,
    source_path_label: str,
    errors: list[str],
) -> tuple[bytes, int] | None:
    """Verify a pinned git regular-file blob byte-for-byte with hardened git invocations."""
    repo_name = source.get("git_repo")
    git_path = source.get("git_path")
    commit = source.get("version")
    expected_sha = source.get("sha256")

    # Skip execution if static schema fields already failed validation.
    if (
        not isinstance(repo_name, str)
        or not isinstance(git_path, str)
        or _has_forbidden_path_chars(repo_name)
        or _has_control_chars(repo_name)
        or _has_forbidden_path_chars(git_path)
        or _has_control_chars(git_path)
        or not isinstance(commit, str)
        or GIT_COMMIT_RE.fullmatch(commit) is None
        or not isinstance(expected_sha, str)
        or SHA256_RE.fullmatch(expected_sha) is None
    ):
        return None

    repo_dir: Path | None = None
    git_cmd_prefix: list[str]
    if git_repos is not None and repo_name in git_repos:
        candidate = git_repos[repo_name]
        try:
            resolved_repo = candidate.resolve(strict=True)
        except (FileNotFoundError, OSError, ValueError, RuntimeError) as exc:
            errors.append(
                f"{source_path_label}: cannot resolve --git-repos path for {repo_name!r}: {exc}"
            )
            return None
        try:
            if not os.path.isdir(resolved_repo):
                errors.append(
                    f"{source_path_label}: --git-repos path for {repo_name!r} is not a directory"
                )
                return None
            # Fail closed on unreadable/unsearchable repo directories (e.g. chmod 000) without traceback.
            try:
                os.lstat(resolved_repo / ".git")
            except FileNotFoundError:
                try:
                    os.lstat(resolved_repo / "HEAD")
                except FileNotFoundError:
                    pass
            has_dot_git = os.path.lexists(resolved_repo / ".git")
            is_bare_layout = (
                not has_dot_git
                and os.path.isfile(resolved_repo / "HEAD")
                and os.path.isdir(resolved_repo / "objects")
            )
        except OSError as exc:
            errors.append(
                f"{source_path_label}: cannot access --git-repos path for {repo_name!r}: {exc}"
            )
            return None
        repo_dir = resolved_repo
        if has_dot_git:
            git_cmd_prefix = ["git", "--no-pager", "--literal-pathspecs", "-C", str(repo_dir)]
        elif is_bare_layout:
            # Explicit bare repo passed via --git-repos: requires explicit --git-dir under safe.bareRepository=explicit
            git_cmd_prefix = ["git", "--no-pager", "--literal-pathspecs", "--git-dir", str(repo_dir)]
        else:
            git_cmd_prefix = ["git", "--no-pager", "--literal-pathspecs", "-C", str(repo_dir)]
    elif git_root is not None:
        repo_dir = _resolve_contained_path(
            repo_name,
            git_root,
            f"{source_path_label}.git_repo",
            "--git-root",
            errors,
            expect_dir=True,
        )
        if repo_dir is None:
            return None
        # Reject bare/embedded, unreadable, escaping symlink, or escaping gitdir repositories under --git-root.
        if not _validate_git_root_marker(
            repo_dir, git_root, repo_name, f"{source_path_label}.git_repo", errors
        ):
            return None
        git_cmd_prefix = ["git", "--no-pager", "--literal-pathspecs", "-C", str(repo_dir)]
    else:
        errors.append(
            f"{source_path_label}: git_repo {repo_name!r} not found in --git-repos or --git-root"
        )
        return None

    spec = f"{commit}:{git_path}"
    git_env = _build_hardened_git_env(repo_dir.parent)

    # 1. Verify version is an actual git commit (reject tree/blob/tag SHAs and missing objects).
    try:
        commit_type_proc = subprocess.run(
            [*git_cmd_prefix, "cat-file", "-t", commit],
            capture_output=True,
            check=False,
            timeout=GIT_SUBPROCESS_TIMEOUT_SECS,
            env=git_env,
        )
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        errors.append(f"{source_path_label}: git cat-file -t failed: {exc}")
        return None

    if commit_type_proc.returncode != 0:
        detail = commit_type_proc.stderr.decode("utf-8", errors="replace").strip()
        errors.append(
            f"{source_path_label}: git object not found ({repo_name}@{commit})"
            + (f": {detail}" if detail else "")
        )
        return None

    commit_type = commit_type_proc.stdout.decode("utf-8", errors="replace").strip()
    if commit_type != "commit":
        errors.append(
            f"{source_path_label}: git version is not a commit ({repo_name}@{commit} has type {commit_type!r})"
        )
        return None

    # 2. Verify tree entry mode is a regular file (100644/100755); reject symlinks (120000),
    # gitlinks/submodules (160000), and trees (040000). Use --full-tree so core.worktree
    # prefix shifts cannot desync ls-tree from commit-root cat-file resolution.
    try:
        ls_proc = subprocess.run(
            [*git_cmd_prefix, "ls-tree", "--full-tree", "-z", commit, "--", git_path],
            capture_output=True,
            check=False,
            timeout=GIT_SUBPROCESS_TIMEOUT_SECS,
            env=git_env,
        )
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        errors.append(f"{source_path_label}: git ls-tree failed: {exc}")
        return None

    if ls_proc.returncode != 0:
        detail = ls_proc.stderr.decode("utf-8", errors="replace").strip()
        errors.append(
            f"{source_path_label}: git object not found ({repo_name}@{spec})"
            + (f": {detail}" if detail else "")
        )
        return None

    matched_entry: tuple[str, str, str] | None = None
    for raw_entry in ls_proc.stdout.split(b"\x00"):
        if not raw_entry or b"\t" not in raw_entry:
            continue
        meta_b, path_b = raw_entry.split(b"\t", 1)
        try:
            entry_path = path_b.decode("utf-8")
            meta_parts = meta_b.decode("ascii").split(" ")
        except UnicodeDecodeError:
            continue
        if len(meta_parts) == 3 and entry_path == git_path:
            matched_entry = (meta_parts[0], meta_parts[1], meta_parts[2])
            break

    if matched_entry is None:
        errors.append(
            f"{source_path_label}: git object not found ({repo_name}@{spec})"
        )
        return None

    entry_mode, entry_type, _entry_oid = matched_entry
    if entry_type != "blob":
        errors.append(
            f"{source_path_label}: git object {spec!r} has mode {entry_mode!r} and type {entry_type!r}, expected 'blob'"
        )
        return None
    if entry_mode not in ("100644", "100755"):
        errors.append(
            f"{source_path_label}: git object {spec!r} has non-regular mode {entry_mode!r} (symlinks and special git modes rejected; expected '100644' or '100755')"
        )
        return None

    # 3. Enforce hard blob size cap BEFORE reading blob bytes (prevents OOM DoS & lazy fetch).
    try:
        size_proc = subprocess.run(
            [*git_cmd_prefix, "cat-file", "-s", spec],
            capture_output=True,
            check=False,
            timeout=GIT_SUBPROCESS_TIMEOUT_SECS,
            env=git_env,
        )
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        errors.append(f"{source_path_label}: git cat-file -s failed: {exc}")
        return None

    if size_proc.returncode != 0:
        detail = size_proc.stderr.decode("utf-8", errors="replace").strip()
        errors.append(
            f"{source_path_label}: git object not found ({repo_name}@{spec})"
            + (f": {detail}" if detail else "")
        )
        return None

    size_text = size_proc.stdout.decode("utf-8", errors="replace").strip()
    try:
        blob_size = int(size_text)
    except ValueError:
        errors.append(
            f"{source_path_label}: git cat-file -s returned non-integer size {size_text!r} for {spec!r}"
        )
        return None
    if blob_size < 0 or blob_size > MAX_GIT_BLOB_BYTES:
        errors.append(
            f"{source_path_label}: git blob {spec!r} size {blob_size} bytes exceeds maximum {MAX_GIT_BLOB_BYTES} bytes"
        )
        return None

    # 4. Read bounded blob bytes and verify byte-for-byte sha256 + UTF-8 + LF line count.
    try:
        blob_proc = subprocess.run(
            [*git_cmd_prefix, "cat-file", "-p", spec],
            capture_output=True,
            check=False,
            timeout=GIT_SUBPROCESS_TIMEOUT_SECS,
            env=git_env,
        )
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        errors.append(f"{source_path_label}: git cat-file -p failed: {exc}")
        return None

    if blob_proc.returncode != 0:
        detail = blob_proc.stderr.decode("utf-8", errors="replace").strip()
        errors.append(
            f"{source_path_label}: git cat-file -p failed ({repo_name}@{spec})"
            + (f": {detail}" if detail else "")
        )
        return None

    raw_bytes = blob_proc.stdout
    if len(raw_bytes) > MAX_GIT_BLOB_BYTES:
        errors.append(
            f"{source_path_label}: git blob {spec!r} exceeds maximum {MAX_GIT_BLOB_BYTES} bytes"
        )
        return None

    actual_sha = hashlib.sha256(raw_bytes).hexdigest()
    if actual_sha != expected_sha:
        errors.append(
            f"{source_path_label}: git blob sha256 mismatch (expected {expected_sha}, got {actual_sha})"
        )
        return None

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        errors.append(
            f"{source_path_label}: git blob {spec!r} is not valid UTF-8: {exc}"
        )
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
    """Return mapping of counter/objection id -> {status, summary, author, claim_id, check}."""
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
                    "check": c.get("check"),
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


def _extract_next_check_ids(record: dict[str, Any]) -> set[str]:
    """Return set of next_checks[].id declared in record."""
    out: set[str] = set()
    ncs = record.get("next_checks")
    if not isinstance(ncs, list):
        return out
    for nc in ncs:
        if isinstance(nc, dict) and _is_non_empty_str(nc.get("id")):
            out.add(nc["id"])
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
        oid_norm = _normalize_origin_id(src.get("origin_id"))
        sha_key = f"sha256:{sha}" if _is_non_empty_str(sha) else None
        oid_key = f"origin:{oid_norm}" if oid_norm else None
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
        oid_norm = _normalize_origin_id(src.get("origin_id"))
        if _is_non_empty_str(sha):
            nodes.append(f"sha256:{sha}")
        elif oid_norm:
            nodes.append(f"origin:{oid_norm}")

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
    record_dir: Path | None = None,
    brief_root: Path | None = None,
    git_repos: dict[str, Path] | None = None,
    git_root: Path | None = None,
    previous: Any = _UNSET,
) -> dict[str, Any]:
    """Validate a pollard/0.1 or pollard/0.2 record deterministically and read-only.

    Returns a JSON-serializable report with keys:
      ok, schema_version, sources_verified, errors, warnings, accounting
    """
    errors: list[str] = []
    warnings: list[str] = []

    if not isinstance(record, dict):
        return {
            "ok": False,
            "schema_version": SCHEMA_VERSION_0_1,
            "sources_verified": False,
            "errors": ["root: record must be a JSON object"],
            "warnings": [],
            "accounting": {},
        }

    raw_version = record.get("schema_version")
    is_v02 = raw_version == SCHEMA_VERSION_0_2
    report_schema_version = (
        raw_version if _str_in(raw_version, SUPPORTED_SCHEMA_VERSIONS) else SCHEMA_VERSION_0_1
    )

    top_level_allowed = TOP_LEVEL_ALLOWED_0_2 if is_v02 else TOP_LEVEL_ALLOWED_0_1
    source_allowed = SOURCE_ALLOWED_0_2 if is_v02 else SOURCE_ALLOWED_0_1
    claim_allowed = CLAIM_ALLOWED_0_2 if is_v02 else CLAIM_ALLOWED_0_1
    counter_allowed = COUNTER_ALLOWED_0_2 if is_v02 else COUNTER_ALLOWED_0_1
    experiment_allowed = EXPERIMENT_ALLOWED_0_2 if is_v02 else EXPERIMENT_ALLOWED_0_1

    _check_keys(record, top_level_allowed, "root", errors)
    for req in sorted(TOP_LEVEL_REQUIRED):
        if req not in record:
            errors.append(f"root.{req}: missing required field")

    # 1. Core scalar metadata
    if not _str_in(raw_version, SUPPORTED_SCHEMA_VERSIONS):
        errors.append(
            f"root.schema_version: expected one of {sorted(SUPPORTED_SCHEMA_VERSIONS)}, got {raw_version!r}"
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

    # 1b. pollard/0.2 optional brief_ref and declared sources_root
    brief_verified: bool | None = None
    if is_v02 and "brief_ref" in record and record["brief_ref"] is not None:
        brief_rel = _validate_relative_path(
            record["brief_ref"], "root.brief_ref", errors, allow_dot=False
        )
        if brief_rel is not None:
            if brief_root is not None:
                brief_verified = _verify_brief_file(
                    brief_rel, brief_root, "--brief-root", errors
                )
            elif sources_root is not None:
                brief_verified = _verify_brief_file(
                    brief_rel, sources_root, "--sources-root", errors
                )
            else:
                brief_verified = False
                warnings.append(
                    "brief_verified=false: neither --brief-root nor --sources-root supplied; brief_ref not verified on disk"
                )
        else:
            brief_verified = False

    declared_sources_root: str | None = None
    if is_v02 and "sources_root" in record and record["sources_root"] is not None:
        declared_sources_root = _validate_relative_path(
            record["sources_root"], "root.sources_root", errors, allow_dot=True
        )

    # Determine effective sources root: CLI --sources-root always overrides record.sources_root.
    effective_sources_root: Path | None = None
    sources_root_label = "--sources-root"
    declared_sources_root_failed = False
    if sources_root is not None:
        effective_sources_root = sources_root
        sources_root_label = "--sources-root"
    elif is_v02 and declared_sources_root is not None and record_dir is not None:
        resolved_sr = _resolve_contained_path(
            declared_sources_root,
            record_dir,
            "root.sources_root",
            "record directory",
            errors,
            expect_dir=True,
        )
        if resolved_sr is not None:
            effective_sources_root = resolved_sr
            sources_root_label = "sources_root"
        else:
            declared_sources_root_failed = True

    # 2. Sources
    sources_by_id: dict[str, dict[str, Any]] = {}
    origin_by_sha: dict[str, str] = {}
    origin_by_git_repo: dict[str, str] = {}
    valid_git_sids: set[str] = set()
    sources_raw = record.get("sources")
    if not isinstance(sources_raw, list) or len(sources_raw) == 0:
        errors.append("root.sources: must be a non-empty array")
    else:
        for idx, src in enumerate(sources_raw):
            sp = f"sources[{idx}]"
            if not isinstance(src, dict):
                errors.append(f"{sp}: must be an object")
                continue
            _check_keys(src, source_allowed, sp, errors)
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

            # origin_id: optional in 0.1; mandatory repo/document-level (non-hash) in 0.2
            raw_oid = src.get("origin_id")
            valid_oid_norm: str | None = None
            if is_v02:
                oid_norm = _normalize_origin_id(raw_oid)
                if oid_norm is None:
                    errors.append(
                        f"{sp}.origin_id: required non-empty repo/document-level origin_id in pollard/0.2"
                    )
                else:
                    is_hash_like = (
                        EMBEDDED_SHA256_RE.search(raw_oid) is not None
                        or EMBEDDED_SHA256_RE.search(oid_norm) is not None
                    )
                    if is_hash_like:
                        errors.append(
                            f"{sp}.origin_id: must name a repo/document-level origin, not contain a 64-hex sha256 digest ({oid_norm!r})"
                        )
                    else:
                        valid_oid_norm = oid_norm
                        if valid_sha:
                            prev_oid = origin_by_sha.get(sha)
                            if prev_oid is not None and prev_oid != oid_norm:
                                errors.append(
                                    f"{sp}.origin_id: conflicting origin_id {oid_norm!r} vs {prev_oid!r} for identical sha256 {sha}"
                                )
                            else:
                                origin_by_sha[sha] = oid_norm
            elif "origin_id" in src and raw_oid is not None:
                oid_norm = _normalize_origin_id(raw_oid)
                if oid_norm is None:
                    errors.append(
                        f"{sp}.origin_id: must be a non-empty string when set"
                    )
                elif valid_sha:
                    prev_oid = origin_by_sha.get(sha)
                    if prev_oid is not None and prev_oid != oid_norm:
                        errors.append(
                            f"{sp}.origin_id: conflicting origin_id {oid_norm!r} vs {prev_oid!r} for identical sha256 {sha}"
                        )
                    else:
                        origin_by_sha[sha] = oid_norm

            # pollard/0.2 optional git_repo + git_path (paired with 40-hex commit SHA version)
            if is_v02:
                has_git_repo = "git_repo" in src and src["git_repo"] is not None
                has_git_path = "git_path" in src and src["git_path"] is not None
                if has_git_repo != has_git_path:
                    errors.append(
                        f"{sp}: git_repo and git_path must both be set together"
                    )
                elif has_git_repo and has_git_path:
                    ok_repo = _validate_git_repo_name(
                        src["git_repo"], f"{sp}.git_repo", errors
                    )
                    ok_path = _validate_git_path(
                        src["git_path"], f"{sp}.git_path", errors
                    )
                    if ok_repo is not None and valid_oid_norm is not None:
                        prev_repo_oid = origin_by_git_repo.get(ok_repo)
                        if prev_repo_oid is not None and prev_repo_oid != valid_oid_norm:
                            errors.append(
                                f"{sp}.origin_id: conflicting origin_id {valid_oid_norm!r} vs {prev_repo_oid!r} for git_repo {ok_repo!r}"
                            )
                        else:
                            origin_by_git_repo[ok_repo] = valid_oid_norm
                    ver = src.get("version")
                    ok_commit = (
                        isinstance(ver, str) and GIT_COMMIT_RE.fullmatch(ver) is not None
                    )
                    if not ok_commit:
                        errors.append(
                            f"{sp}.version: git source requires 40-character lowercase hex commit SHA, got {ver!r}"
                        )
                    if (
                        ok_repo is not None
                        and ok_path is not None
                        and ok_commit
                        and valid_sha
                        and isinstance(sid, str)
                        and sid in sources_by_id
                    ):
                        valid_git_sids.add(sid)

    # Verify all declared sources up front when --sources-root / record.sources_root /
    # --git-repos / --git-root are supplied so unreferenced sources cannot smuggle
    # broken hashes or path escapes.
    verified_line_counts: dict[str, int | None] = {}
    verified_source_ids: set[str] = set()
    unverified_file_sids: list[str] = []
    unverified_git_sids: list[str] = []
    git_verified_count = 0
    has_git_config = (git_repos is not None) or (git_root is not None)

    source_errors_before = len(errors)
    if effective_sources_root is None and not has_git_config:
        if not declared_sources_root_failed:
            warnings.append(
                "sources_verified=false: --sources-root omitted; pinned source hashes and line bounds were not verified against disk"
            )
    else:
        for sid, src in sources_by_id.items():
            is_git_src = is_v02 and (
                src.get("git_repo") is not None or src.get("git_path") is not None
            )
            has_snapshot = _is_non_empty_str(src.get("snapshot_path"))
            if is_git_src:
                ok_this = True
                if has_git_config:
                    if sid in valid_git_sids:
                        res_git = _resolve_git_source(
                            src, git_repos, git_root, f"sources[{sid}]", errors
                        )
                        if res_git is not None:
                            verified_line_counts[sid] = res_git[1]
                            git_verified_count += 1
                        else:
                            ok_this = False
                    else:
                        ok_this = False
                else:
                    # Never report git provenance as verified when --git-repos/--git-root
                    # is omitted, even if snapshot_path is verified on disk.
                    ok_this = False
                    unverified_git_sids.append(sid)

                if effective_sources_root is not None and has_snapshot:
                    res_snap = _resolve_source_file(
                        src,
                        effective_sources_root,
                        f"sources[{sid}]",
                        errors,
                        root_label=sources_root_label,
                    )
                    if res_snap is not None:
                        verified_line_counts.setdefault(sid, res_snap[1])
                    else:
                        ok_this = False

                if has_git_config and ok_this:
                    verified_source_ids.add(sid)
            else:
                if effective_sources_root is not None:
                    res_file = _resolve_source_file(
                        src,
                        effective_sources_root,
                        f"sources[{sid}]",
                        errors,
                        root_label=sources_root_label,
                    )
                    if res_file is not None:
                        verified_line_counts[sid] = res_file[1]
                        verified_source_ids.add(sid)
                else:
                    unverified_file_sids.append(sid)

        if unverified_file_sids:
            warnings.append(
                f"sources_verified=false: --sources-root omitted for non-git sources ({', '.join(sorted(unverified_file_sids))})"
            )
        if unverified_git_sids:
            warnings.append(
                f"sources_verified=false: --git-repos/--git-root omitted for git sources ({', '.join(sorted(unverified_git_sids))}); git provenance was not verified"
            )

    sources_verified = (
        bool(sources_by_id)
        and (len(verified_source_ids) == len(sources_by_id))
        and (len(errors) == source_errors_before)
        and not declared_sources_root_failed
    )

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
            _check_keys(
                claim,
                claim_allowed,
                cp,
                errors,
                removed_fields=CLAIM_REMOVED_0_2 if is_v02 else None,
            )

            cid = claim.get("id")
            if not (isinstance(cid, str) and ID_RE.fullmatch(cid)):
                errors.append(f"{cp}.id: invalid claim id {cid!r}")
            elif cid in claims_by_id:
                errors.append(f"{cp}.id: duplicate claim id {cid!r}")
            else:
                claims_by_id[cid] = claim

            stmt = claim.get("statement")
            if not _is_non_empty_str(stmt):
                errors.append(f"{cp}.statement: required non-empty string")
            elif is_v02:
                atomic_reasons = _check_atomic_claim_statement(stmt)
                if atomic_reasons:
                    warnings.append(
                        f"{cp}.statement: bundles multiple facts ({', '.join(atomic_reasons)}); keep one atomic fact per claim"
                    )

            if not _str_in(claim.get("kind"), CLAIM_KINDS):
                errors.append(
                    f"{cp}.kind: must be one of {sorted(CLAIM_KINDS)}"
                )
            if not _str_in(claim.get("evidence_kind"), EVIDENCE_KINDS):
                errors.append(
                    f"{cp}.evidence_kind: must be one of {sorted(EVIDENCE_KINDS)}"
                )
            if not is_v02:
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

            # counter[]: required non-empty in 0.1; optional (omitted/null/[]) in 0.2
            # with mandatory non-empty `check` on every present counter entry.
            has_counter_key = "counter" in claim and claim["counter"] is not None
            counters = claim.get("counter")
            if not is_v02:
                if not isinstance(counters, list) or len(counters) == 0:
                    errors.append(
                        f"{cp}.counter: every claim requires at least one counter/objection"
                    )
                    counters_to_check: list[Any] = []
                else:
                    counters_to_check = counters
            else:
                if not has_counter_key:
                    counters_to_check = []
                elif not isinstance(counters, list):
                    errors.append(f"{cp}.counter: must be an array when set")
                    counters_to_check = []
                else:
                    counters_to_check = counters

            for k_idx, ctr in enumerate(counters_to_check):
                kp = f"{cp}.counter[{k_idx}]"
                if not isinstance(ctr, dict):
                    errors.append(f"{kp}: must be an object")
                    continue
                _check_keys(ctr, counter_allowed, kp, errors)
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
                        "check": ctr.get("check"),
                    }
                if not _is_non_empty_str(ctr.get("summary")):
                    errors.append(f"{kp}.summary: required non-empty string")
                if is_v02 and not _is_non_empty_str(ctr.get("check")):
                    errors.append(
                        f"{kp}.check: required non-empty string naming the concrete check that settles this objection"
                    )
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
                    if is_v02:
                        errors.append(
                            f"{cp}.limits: pollard/0.2 requires at least one non-empty qualification/limit"
                        )
                    else:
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

    # 4b. Optional next_checks[] (pollard/0.2) for explicit cheap unchecked host facts
    next_check_ids: set[str] = set()
    if is_v02 and "next_checks" in record and record["next_checks"] is not None:
        next_checks = record["next_checks"]
        if not isinstance(next_checks, list):
            errors.append("root.next_checks: must be an array")
        else:
            for idx, nc in enumerate(next_checks):
                ncp = f"next_checks[{idx}]"
                if not isinstance(nc, dict):
                    errors.append(f"{ncp}: must be an object")
                    continue
                _check_keys(nc, NEXT_CHECK_ALLOWED, ncp, errors)
                ncid = nc.get("id")
                if not (isinstance(ncid, str) and ID_RE.fullmatch(ncid)):
                    errors.append(f"{ncp}.id: invalid next_check id {ncid!r}")
                elif ncid in next_check_ids:
                    errors.append(f"{ncp}.id: duplicate next_check id {ncid!r}")
                else:
                    next_check_ids.add(ncid)
                if not _is_non_empty_str(nc.get("description")):
                    errors.append(f"{ncp}.description: required non-empty string")
                nc_owner = nc.get("owner")
                if not _is_non_empty_str(nc_owner):
                    errors.append(f"{ncp}.owner: required non-empty role string")
                elif "@" in nc_owner:
                    errors.append(
                        f"{ncp}.owner: must name a role, not a personal email or @handle ({nc_owner!r})"
                    )
                if not _is_non_empty_str(nc.get("cost")):
                    errors.append(f"{ncp}.cost: required non-empty string")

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
    dec_dt: datetime | None = None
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
        _check_keys(exp, experiment_allowed, "experiment", errors)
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
        if is_v02 and "check_by" in exp and exp["check_by"] is not None:
            if _parse_iso_date(exp["check_by"]) is None:
                errors.append(
                    f"experiment.check_by: must be a real calendar date in strict YYYY-MM-DD format, got {exp['check_by']!r}"
                )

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
    if dec_dt is not None and adopt_dt is not None and adopt_dt < dec_dt:
        warnings.append(
            f"decision_after_adoption: adoption.observed_at ({record['adoption'].get('observed_at')!r}) "
            f"predates decision.decided_at ({dec.get('decided_at')!r})"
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
                previous.get("schema_version") == SCHEMA_VERSION_0_2
                and raw_version == SCHEMA_VERSION_0_1
            ):
                errors.append(
                    "previous: cannot downgrade schema_version from 'pollard/0.2' to 'pollard/0.1'"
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

            # Retained claims must keep immutable statements under the same ID (N-6);
            # disappearing claims (even without counters) emit a deterministic warning.
            for cid, prev_stmt in sorted(prev_claims.items()):
                if cid not in claims_by_id:
                    warnings.append(
                        f"continuity: claim {cid!r} from previous revision disappeared in current revision"
                    )
                elif claims_by_id[cid].get("statement") != prev_stmt:
                    errors.append(
                        f"continuity: claim {cid!r} statement mutated under the same id"
                    )

            # Disappearing next_checks[] IDs emit a deterministic warning.
            prev_next_checks = _extract_next_check_ids(previous)
            for ncid in sorted(prev_next_checks):
                if ncid not in next_check_ids:
                    warnings.append(
                        f"continuity: next_check {ncid!r} from previous revision disappeared in current revision"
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
                    if (
                        prev_info.get("check") is not None
                        and curr_info.get("check") != prev_info.get("check")
                    ):
                        errors.append(
                            f"continuity: objection {oid!r} check mutated under the same id (supersede with a new id instead)"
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

    accounting: dict[str, Any] = {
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
    if is_v02:
        accounting["next_check_count"] = len(next_check_ids)
        accounting["brief_verified"] = brief_verified
        accounting["git_verified_source_count"] = git_verified_count

    return {
        "ok": len(errors) == 0,
        "schema_version": report_schema_version,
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
                    "schema_version": SCHEMA_VERSION_0_1,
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


def _parse_git_repos_args(raw_items: list[str] | None) -> tuple[dict[str, Path] | None, str | None]:
    if not raw_items:
        return None, None
    mapping: dict[str, Path] = {}
    for item in raw_items:
        if "=" not in item:
            return None, f"--git-repos entry must be NAME=PATH: {item!r}"
        name, raw_path = item.split("=", 1)
        name_errs: list[str] = []
        if _validate_git_repo_name(name, "--git-repos", name_errs) is None:
            return None, name_errs[0]
        if not _is_non_empty_str(raw_path) or _has_forbidden_path_chars(raw_path):
            return None, f"--git-repos path invalid for {name!r}: {raw_path!r}"
        repo_path = Path(raw_path)
        try:
            is_dir = repo_path.is_dir()
            resolved = repo_path.resolve(strict=True) if is_dir else None
        except (OSError, ValueError) as exc:
            return None, f"--git-repos path invalid for {name!r}: {exc}"
        if not is_dir or resolved is None:
            return None, f"--git-repos path for {name!r} is not an existing directory: {raw_path}"
        if name in mapping and mapping[name].resolve(strict=True) != resolved:
            return None, f"--git-repos duplicate repo name {name!r} with conflicting paths"
        mapping[name] = repo_path
    return mapping, None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Offline deterministic read-only validator for pollard/0.1 and pollard/0.2 records."
    )
    parser.add_argument("record", type=Path, help="Path to pollard JSON record")
    parser.add_argument(
        "--sources-root",
        type=Path,
        default=None,
        help="Optional root directory containing pinned source snapshots (overrides record.sources_root)",
    )
    parser.add_argument(
        "--brief-root",
        type=Path,
        default=None,
        help="Optional root directory containing the Markdown brief referenced by brief_ref (pollard/0.2)",
    )
    parser.add_argument(
        "--git-repos",
        action="append",
        default=None,
        metavar="NAME=PATH",
        help="Repeatable NAME=PATH mapping for local git repository checkouts (pollard/0.2)",
    )
    parser.add_argument(
        "--git-root",
        type=Path,
        default=None,
        help="Optional root directory containing local git repository checkouts named by git_repo (pollard/0.2)",
    )
    parser.add_argument(
        "--previous",
        type=Path,
        default=None,
        help="Optional previous pollard JSON revision for objection-continuity checks",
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

    for flag_name, flag_val in (
        ("--sources-root", args.sources_root),
        ("--brief-root", args.brief_root),
        ("--git-root", args.git_root),
    ):
        if flag_val is not None:
            try:
                is_dir = flag_val.is_dir()
            except (OSError, ValueError) as exc:
                return _emit_error(f"{flag_name} invalid: {exc}", as_json=args.json)
            if not is_dir:
                return _emit_error(
                    f"{flag_name} is not an existing directory: {flag_val}",
                    as_json=args.json,
                )

    git_repos, git_repos_err = _parse_git_repos_args(args.git_repos)
    if git_repos_err is not None:
        return _emit_error(git_repos_err, as_json=args.json)

    report = validate_record(
        record,
        sources_root=args.sources_root,
        record_dir=args.record.parent,
        brief_root=args.brief_root,
        git_repos=git_repos,
        git_root=args.git_root,
        previous=previous,
    )
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        status = "PASS" if report["ok"] else "FAIL"
        acc = report["accounting"]
        ver_note = "" if report["sources_verified"] else ", sources_verified=false"
        print(
            f"{report['schema_version']} validation: {status} "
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
