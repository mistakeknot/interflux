#!/usr/bin/env python3
"""Offline, deterministic CLI helper for brief-first pollard/0.2 workflows.

Scaffolds a one-page Markdown brief alongside a compact pollard/0.2 JSON
appendix (`init`), applies receipt-locked `decision`, `adoption`, `outcome`,
and `status_changes` transitions (`revise`, `record-decision`,
`record-adoption`, `record-outcome`) with fail-closed `pollard_validate.py
--previous` verification prior to atomic write, and scans records for due
outcome checks (`due`).

Zero external dependencies (Python stdlib only), zero network calls, zero model
invocations, and zero host verdict mutations.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
VALIDATOR_SCRIPT = SCRIPTS_DIR / "pollard_validate.py"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import pollard_validate as pv  # noqa: E402

RFC3339_SUFFIX_RE = re.compile(
    r"@(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|\+00:00))$"
)
LINE_FRAG_RE = re.compile(r"^L([1-9][0-9]{0,8})(?:-L?([1-9][0-9]{0,8}))?$")
MD_BLOCK_PREFIX_RE = re.compile(
    r"^(?:#{1,6}(?:\s|$)|>|\s*[-*+](?:\s|$)|(?:[-*_]\s*){3,}$|```|~~~|\d+[.)]\s)"
)

DEFAULT_LIMIT = (
    "Initial brief scope; verify unchecked host/runtime facts in next_checks before adopting."
)
DEFAULT_PREDICTION = (
    "Following the brief recommendation improves target workflow quality without raising defect escape."
)
DEFAULT_FALSIFIER = (
    "Revert or revise if post-adoption verification shows defect escape or latency regression beyond threshold."
)
DEFAULT_NEXT_CHECK_DESC = (
    "Run independent cross-lab reader check on pinned line citations, limits[], and falsifier."
)


class RecordError(ValueError):
    """Fail-closed operational or validation error."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _format_utc(dt: datetime) -> str:
    utc_dt = dt.astimezone(timezone.utc)
    if utc_dt.microsecond:
        return utc_dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _next_as_of(prev_as_of_raw: Any, explicit_as_of: str | None) -> str:
    if explicit_as_of is not None:
        return explicit_as_of
    now_dt = _utc_now()
    prev_dt = pv._parse_utc_rfc3339(prev_as_of_raw)
    if prev_dt is not None and now_dt <= prev_dt:
        # Advance cleanly by at least 1 whole second past prev_dt so fast sequential
        # revisions always satisfy `curr_as_of > prev_as_of`.
        bumped = prev_dt.replace(microsecond=0) + timedelta(seconds=1)
        if bumped <= prev_dt:
            bumped += timedelta(seconds=1)
        return _format_utc(bumped)
    return _format_utc(now_dt)


def _safe_text_for_stderr(msg: str) -> str:
    """Ensure stderr printing never fails with UnicodeEncodeError on surrogates."""
    return msg.encode("utf-8", errors="backslashreplace").decode("utf-8")


def _validate_clean_text(value: str, label: str) -> str:
    """Reject Unicode control (Cc), bidi/format (Cf), surrogate (Cs), and Zl/Zp separators."""
    for ch in value:
        code = ord(ch)
        if 0xD800 <= code <= 0xDFFF:
            raise RecordError(f"{label}: contains invalid Unicode surrogate character")
        cat = unicodedata.category(ch)
        if cat in ("Cc", "Cf", "Cs", "Zl", "Zp"):
            raise RecordError(
                f"{label}: contains disallowed Unicode character U+{code:04X} (category {cat})"
            )
    return value


def _validate_optional_clean_text(value: str | None, label: str) -> str | None:
    if value is None:
        return None
    return _validate_clean_text(value, label)


def _validate_clean_path_arg(path: Path | None, label: str) -> None:
    if path is None:
        return
    raw = str(path)
    if pv._has_forbidden_path_chars(raw) or pv._has_control_chars(raw):
        raise RecordError(f"{label}: path contains forbidden control, NUL, or surrogate characters")


def _current_umask() -> int:
    cur = os.umask(0o077)
    os.umask(cur)
    return cur


def _default_new_file_mode(visibility: Any) -> int:
    if visibility == "private":
        return 0o600
    return 0o666 & ~_current_umask()


def _resolve_write_mode(
    existing_mode: int | None,
    *,
    visibility: Any,
    in_place: bool,
) -> int:
    if in_place and existing_mode is not None:
        return existing_mode
    if existing_mode is not None:
        if visibility == "private":
            return existing_mode & 0o600
        return existing_mode
    return _default_new_file_mode(visibility)


def _check_safe_output_path(path: Path, *, allow_existing: bool) -> int | None:
    """Verify output path safety via lstat; return existing regular file mode or None."""
    raw = str(path)
    if pv._has_forbidden_path_chars(raw) or pv._has_control_chars(raw):
        raise RecordError(f"unsafe output path containing control/NUL/surrogate chars: {raw!r}")
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise RecordError(f"cannot inspect output path {path}: {exc}") from exc

    if stat.S_ISLNK(st.st_mode):
        raise RecordError(f"refusing to write through symlink output path: {path}")
    if stat.S_ISDIR(st.st_mode):
        raise RecordError(f"output path is a directory: {path}")
    if not stat.S_ISREG(st.st_mode):
        raise RecordError(
            f"refusing to write to non-regular output path (FIFO/socket/device): {path}"
        )
    if not allow_existing:
        raise RecordError(f"output file already exists (pass --force to overwrite): {path}")
    return stat.S_IMODE(st.st_mode)


def _check_parent_creatable(path: Path) -> None:
    """Fail closed before staging if any existing ancestor of path.parent is not a directory."""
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
            raise RecordError(f"cannot inspect parent directory {probe}: {exc}") from exc
        if not stat.S_ISDIR(st.st_mode):
            raise RecordError(f"parent path is not a directory: {probe}")
        return


def _atomic_write_text(path: Path, text: str, *, mode: int) -> None:
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(text.encode("utf-8"))
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _run_validator_cli(
    record_path: Path,
    *,
    previous_path: Path | None = None,
    sources_root: Path | None = None,
    brief_root: Path | None = None,
    git_root: Path | None = None,
    git_repos_raw: list[str] | None = None,
) -> tuple[int, dict[str, Any]]:
    cmd: list[str] = [sys.executable, str(VALIDATOR_SCRIPT), str(record_path), "--json"]
    if previous_path is not None:
        cmd.extend(["--previous", str(previous_path)])
    if sources_root is not None:
        cmd.extend(["--sources-root", str(sources_root)])
    if brief_root is not None:
        cmd.extend(["--brief-root", str(brief_root)])
    if git_root is not None:
        cmd.extend(["--git-root", str(git_root)])
    for item in git_repos_raw or ():
        cmd.extend(["--git-repos", item])

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeError, ValueError) as exc:
        return 2, {
            "ok": False,
            "schema_version": pv.SCHEMA_VERSION_0_2,
            "sources_verified": False,
            "errors": [f"validator invocation failed: {exc}"],
            "warnings": [],
            "accounting": {},
        }
    try:
        report = json.loads(proc.stdout)
    except (ValueError, json.JSONDecodeError) as exc:
        detail = proc.stderr.strip() or proc.stdout.strip() or str(exc)
        return proc.returncode or 2, {
            "ok": False,
            "schema_version": pv.SCHEMA_VERSION_0_2,
            "sources_verified": False,
            "errors": [f"validator failed to emit JSON report: {detail}"],
            "warnings": [],
            "accounting": {},
        }
    return proc.returncode, report


def _default_claim_statement(question: str) -> str:
    cleaned = " ".join(question.replace(";", ",").splitlines()).strip()
    cleaned = cleaned.rstrip("?.!")
    if not cleaned:
        cleaned = "the proposed option"
    stmt = f"Initial investigation scope covers {cleaned}."
    if len(stmt) > pv.MAX_ATOMIC_CLAIM_CHARS:
        stmt = stmt[: pv.MAX_ATOMIC_CLAIM_CHARS - 1].rstrip() + "."
    return stmt


def _escape_md_line(text: str) -> str:
    """Prevent single-line prose values from injecting Markdown headings, block constructs, or raw HTML."""
    cleaned = " ".join(text.splitlines()).strip()
    cleaned = cleaned.replace("<", "&lt;")
    if MD_BLOCK_PREFIX_RE.match(cleaned):
        return "\\" + cleaned
    return cleaned


def _format_md_code(text: str) -> str:
    """Format inline Markdown code safely regardless of embedded backticks."""
    cleaned = " ".join(text.splitlines()).strip()
    longest = 0
    cur = 0
    for ch in cleaned:
        if ch == "`":
            cur += 1
            if cur > longest:
                longest = cur
        else:
            cur = 0
    fence = "`" * (longest + 1)
    if (
        cleaned.startswith("`")
        or cleaned.endswith("`")
        or cleaned.startswith(" ")
        or cleaned.endswith(" ")
    ):
        return f"{fence} {cleaned} {fence}"
    return f"{fence}{cleaned}{fence}"


def _render_brief_markdown(
    *,
    record_id: str,
    as_of: str,
    owner: str,
    visibility: str,
    question: str,
    insight_ref: str | None,
    recommendation: str,
    claim_statement: str,
    limits: list[str],
    prediction: str,
    falsifier: str,
    check_by: str | None = None,
    next_check_desc: str,
    next_check_owner: str,
    next_check_cost: str,
    sources_summary: list[str],
    decision: dict[str, str] | None = None,
    decided_by: str | None = None,
    decision_evidence_ref: str | None = None,
) -> str:
    insight_line = f"- **Insight ref:** {_format_md_code(insight_ref)}\n" if insight_ref else ""
    sources_lines = "\n".join(f"- {item}" for item in sources_summary)
    limits_lines = "\n".join(f"- {_escape_md_line(lim)}" for lim in limits)
    if decision is not None:
        status_summary = (
            f"{_format_md_code(decision['status'])} "
            f"({_format_md_code(decision['receipt_id'])}) / `UNKNOWN` / `UNKNOWN`"
        )
        decision_lines = [
            f"- **Status:** {_format_md_code(decision['status'])}",
            f"- **Receipt ID:** {_format_md_code(decision['receipt_id'])}",
            f"- **Decided at:** {_format_md_code(decision['decided_at'])}",
            f"- **Authority:** {_format_md_code(decision['authority'])}",
        ]
        if decided_by is not None:
            decision_lines.append(f"- **Decided by:** {_format_md_code(decided_by)}")
        if decision_evidence_ref is not None:
            decision_lines.append(
                f"- **Decision evidence ref:** {_format_md_code(decision_evidence_ref)}"
            )
        decision_section = (
            "## Ratified Decision\n\n" + "\n".join(decision_lines) + "\n\n"
        )
    else:
        status_summary = "`pending` / `UNKNOWN` / `UNKNOWN`"
        decision_section = ""
    check_by_line = f"- **Check by:** {_format_md_code(check_by)}\n" if check_by else ""
    return (
        f"# Pollard Brief: {_escape_md_line(record_id)}\n\n"
        f"- **As of:** {_format_md_code(as_of)}\n"
        f"- **Owner:** {_format_md_code(owner)}\n"
        f"- **Visibility:** {_format_md_code(visibility)}\n"
        f"{insight_line}"
        f"- **Decision / Adoption / Outcome:** {status_summary}\n\n"
        f"## Question\n\n"
        f"{_escape_md_line(question)}\n\n"
        f"{decision_section}"
        f"## Recommendation\n\n"
        f"{_escape_md_line(recommendation)}\n\n"
        f"## Decision-Bearing Claim & Pinned Evidence\n\n"
        f"- **CLM-1:** {_escape_md_line(claim_statement)}\n"
        f"{sources_lines}\n\n"
        f"## Limits & Unchecked Facts\n\n"
        f"{limits_lines}\n"
        f"- **Next check (`CHK-1`, {_format_md_code(next_check_owner)}, {_format_md_code(next_check_cost)}):** {_escape_md_line(next_check_desc)}\n\n"
        f"## Prediction & Falsifier\n\n"
        f"- **Prediction:** {_escape_md_line(prediction)}\n"
        f"- **Falsifier:** {_escape_md_line(falsifier)}\n"
        f"{check_by_line}\n"
        f"## Escalation & Review\n\n"
        f"- Post-decision receipt & `adoption -> outcome` tracker (`pollard/0.2` appendix in `record.json`; pre-decision deliberation uses cross-lab-audited interactive tradeoffs).\n"
        f"- Escalate only on genuine contradiction or high stakes (`/pollard:interpeer` or `/pollard:dialectic`; multi-agent council remains parked until the 4-case Graduation Bar passes).\n"
        f"- Route consequential records to one independent cross-lab reader (`limits[]`, `falsifier`, pinned line checks) and close the loop with `record-adoption` / `record-outcome`.\n"
    )


def _split_source_line_range(
    spec: str,
    flag_name: str,
) -> tuple[str, tuple[int, int] | None]:
    """Split optional trailing #L<start>[-L<end>] line range fragment from a source spec."""
    _validate_clean_text(spec, flag_name)
    if "#" not in spec:
        return spec, None
    base, frag = spec.rsplit("#", 1)
    if not base:
        raise RecordError(f"{flag_name}: missing source target before #{frag!r}")
    m = LINE_FRAG_RE.fullmatch(frag)
    if not m:
        raise RecordError(
            f"{flag_name}: invalid line range fragment #{frag!r} "
            "(expected #L<start> or #L<start>-L<end>)"
        )
    start = int(m.group(1))
    end = int(m.group(2)) if m.group(2) is not None else start
    if start < 1 or end < start:
        raise RecordError(
            f"{flag_name}: invalid line range #L{start}-L{end} (require 1 <= start <= end)"
        )
    return base, (start, end)


def _format_support_pointer(
    source_id: str,
    line_range: tuple[int, int] | None,
    line_count: int,
    flag_name: str,
) -> str:
    if line_range is None:
        return f"{source_id}@L1"
    start, end = line_range
    if start < 1 or end < start or end > line_count:
        raise RecordError(
            f"{flag_name}: line range #L{start}-L{end} out of bounds for file with {line_count} lines"
        )
    return f"{source_id}@L{start}-L{end}" if end > start else f"{source_id}@L{start}"


def _pin_local_source(
    rel_path: str,
    sources_root: Path,
    *,
    source_id: str,
    origin_id: str,
    assessment: str,
    forbidden_resolved_paths: set[Path] | None = None,
) -> tuple[dict[str, Any], int]:
    errs: list[str] = []
    valid_rel = pv._validate_relative_path(rel_path, "--source-file", errs, allow_dot=False)
    if valid_rel is None:
        raise RecordError("; ".join(errs))
    resolved = pv._resolve_contained_path(
        valid_rel,
        sources_root,
        "--source-file",
        "--sources-root",
        errs,
        expect_dir=False,
    )
    if resolved is None:
        raise RecordError("; ".join(errs))
    if forbidden_resolved_paths and resolved in forbidden_resolved_paths:
        raise RecordError(
            f"--source-file {valid_rel!r} cannot self-cite the brief or record output file"
        )
    raw_bytes = pv._read_bounded_bytes(
        resolved, pv.MAX_SOURCE_FILE_BYTES, "--source-file", valid_rel, errs
    )
    if raw_bytes is None:
        raise RecordError("; ".join(errs))
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RecordError(f"--source-file {valid_rel!r} is not valid UTF-8: {exc}") from exc
    line_count = pv._count_lines(text)
    if line_count < 1:
        raise RecordError(f"--source-file {valid_rel!r} is empty (0 lines)")
    sha = hashlib.sha256(raw_bytes).hexdigest()
    return (
        {
            "id": source_id,
            "uri": valid_rel,
            "origin_id": origin_id,
            "version": "snapshot",
            "sha256": sha,
            "assessment": assessment,
        },
        line_count,
    )


def _resolve_repo_cmd_prefix(
    repo_name: str,
    git_repos: dict[str, Path] | None,
    git_root: Path | None,
) -> tuple[Path, list[str]]:
    errs: list[str] = []
    if git_repos is not None and repo_name in git_repos:
        candidate = git_repos[repo_name]
        try:
            resolved_repo = candidate.resolve(strict=True)
            if not os.path.isdir(resolved_repo):
                raise RecordError(f"--git-repos path for {repo_name!r} is not a directory")
            try:
                os.lstat(resolved_repo / ".git")
            except FileNotFoundError:
                try:
                    os.lstat(resolved_repo / "HEAD")
                except FileNotFoundError:
                    pass
            has_dot_git = os.path.lexists(resolved_repo / ".git")
            is_bare = (
                not has_dot_git
                and os.path.isfile(resolved_repo / "HEAD")
                and os.path.isdir(resolved_repo / "objects")
            )
        except (OSError, ValueError, RuntimeError) as exc:
            raise RecordError(f"cannot access --git-repos path for {repo_name!r}: {exc}") from exc
        if has_dot_git:
            return resolved_repo, ["git", "--no-pager", "--literal-pathspecs", "-C", str(resolved_repo)]
        if is_bare:
            return resolved_repo, ["git", "--no-pager", "--literal-pathspecs", "--git-dir", str(resolved_repo)]
        return resolved_repo, ["git", "--no-pager", "--literal-pathspecs", "-C", str(resolved_repo)]

    if git_root is not None:
        repo_dir = pv._resolve_contained_path(
            repo_name,
            git_root,
            "--git-source",
            "--git-root",
            errs,
            expect_dir=True,
        )
        if repo_dir is None:
            raise RecordError("; ".join(errs))
        if not pv._validate_git_root_marker(
            repo_dir, git_root, repo_name, "--git-source", errs
        ):
            raise RecordError("; ".join(errs))
        return repo_dir, ["git", "--no-pager", "--literal-pathspecs", "-C", str(repo_dir)]

    raise RecordError(
        f"--git-source requires --git-root or --git-repos mapping for {repo_name!r}"
    )


def _pin_git_source(
    spec_str: str,
    git_repos: dict[str, Path] | None,
    git_root: Path | None,
    *,
    source_id: str,
    explicit_origin_id: str | None,
) -> tuple[dict[str, Any], int]:
    """Pin REPO:PATH[@COMMIT] offline with hardened git invocations."""
    if ":" not in spec_str:
        raise RecordError(
            f"--git-source must have format REPO:PATH[@COMMIT][#L<start>[-L<end>]], got {spec_str!r}"
        )
    repo_name, path_and_rev = spec_str.split(":", 1)
    commit_arg: str | None = None
    if "@" in path_and_rev:
        git_path, commit_arg = path_and_rev.rsplit("@", 1)
    else:
        git_path = path_and_rev

    errs: list[str] = []
    ok_repo = pv._validate_git_repo_name(repo_name, "--git-source", errs)
    ok_path = pv._validate_git_path(git_path, "--git-source", errs)
    if ok_repo is None or ok_path is None:
        raise RecordError("; ".join(errs))

    repo_dir, git_cmd_prefix = _resolve_repo_cmd_prefix(ok_repo, git_repos, git_root)
    git_env = pv._build_hardened_git_env(repo_dir.parent)

    try:
        if commit_arg is None:
            rev_proc = subprocess.run(
                [*git_cmd_prefix, "rev-parse", "--verify", "HEAD^{commit}"],
                capture_output=True,
                text=True,
                check=False,
                timeout=pv.GIT_SUBPROCESS_TIMEOUT_SECS,
                env=git_env,
            )
            if rev_proc.returncode != 0:
                raise RecordError(
                    f"cannot resolve HEAD commit for {ok_repo!r}: {rev_proc.stderr.strip()}"
                )
            commit_sha = rev_proc.stdout.strip()
        else:
            commit_sha = commit_arg.strip()

        if pv.GIT_COMMIT_RE.fullmatch(commit_sha) is None:
            raise RecordError(
                f"--git-source commit must be a 40-char lowercase hex SHA, got {commit_sha!r}"
            )

        ls_proc = subprocess.run(
            [*git_cmd_prefix, "ls-tree", "--full-tree", "-z", commit_sha, "--", ok_path],
            capture_output=True,
            check=False,
            timeout=pv.GIT_SUBPROCESS_TIMEOUT_SECS,
            env=git_env,
        )
        if ls_proc.returncode != 0:
            raise RecordError(
                f"git ls-tree failed for {ok_repo}@{commit_sha}:{ok_path}: "
                f"{ls_proc.stderr.decode('utf-8', errors='replace').strip()}"
            )
        matched_mode: str | None = None
        matched_type: str | None = None
        for raw_entry in ls_proc.stdout.split(b"\x00"):
            if not raw_entry or b"\t" not in raw_entry:
                continue
            meta_b, path_b = raw_entry.split(b"\t", 1)
            try:
                entry_path = path_b.decode("utf-8")
                meta_parts = meta_b.decode("ascii").split(" ")
            except UnicodeDecodeError:
                continue
            if len(meta_parts) == 3 and entry_path == ok_path:
                matched_mode, matched_type = meta_parts[0], meta_parts[1]
                break
        if matched_type != "blob" or matched_mode not in ("100644", "100755"):
            raise RecordError(
                f"git source {ok_repo}@{commit_sha}:{ok_path} must be a regular file blob "
                f"(100644/100755), got type={matched_type!r} mode={matched_mode!r}"
            )

        size_proc = subprocess.run(
            [*git_cmd_prefix, "cat-file", "-s", f"{commit_sha}:{ok_path}"],
            capture_output=True,
            text=True,
            check=False,
            timeout=pv.GIT_SUBPROCESS_TIMEOUT_SECS,
            env=git_env,
        )
        if size_proc.returncode != 0:
            raise RecordError(
                f"git cat-file -s failed for {ok_repo}@{commit_sha}:{ok_path}: {size_proc.stderr.strip()}"
            )
        try:
            blob_size = int(size_proc.stdout.strip())
        except ValueError as exc:
            raise RecordError(f"invalid blob size from git cat-file -s: {size_proc.stdout!r}") from exc
        if blob_size < 0 or blob_size > pv.MAX_GIT_BLOB_BYTES:
            raise RecordError(
                f"git blob {ok_repo}@{commit_sha}:{ok_path} exceeds {pv.MAX_GIT_BLOB_BYTES} bytes"
            )

        blob_proc = subprocess.run(
            [*git_cmd_prefix, "cat-file", "-p", f"{commit_sha}:{ok_path}"],
            capture_output=True,
            check=False,
            timeout=pv.GIT_SUBPROCESS_TIMEOUT_SECS,
            env=git_env,
        )
        if blob_proc.returncode != 0:
            raise RecordError(
                f"git cat-file -p failed for {ok_repo}@{commit_sha}:{ok_path}: "
                f"{blob_proc.stderr.decode('utf-8', errors='replace').strip()}"
            )
    except (OSError, subprocess.TimeoutExpired, UnicodeError) as exc:
        raise RecordError(f"git command failed for {ok_repo}:{ok_path}: {exc}") from exc

    raw_bytes = blob_proc.stdout
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RecordError(
            f"git blob {ok_repo}@{commit_sha}:{ok_path} is not valid UTF-8: {exc}"
        ) from exc
    line_count = pv._count_lines(text)
    if line_count < 1:
        raise RecordError(f"git blob {ok_repo}@{commit_sha}:{ok_path} is empty (0 lines)")
    sha = hashlib.sha256(raw_bytes).hexdigest()
    origin_id = explicit_origin_id or f"repo:{ok_repo}"
    return (
        {
            "id": source_id,
            "uri": f"git://{ok_repo}/{ok_path}@{commit_sha}",
            "origin_id": origin_id,
            "version": commit_sha,
            "sha256": sha,
            "assessment": f"Pinned commit {commit_sha[:12]} blob from {ok_repo}.",
            "git_repo": ok_repo,
            "git_path": ok_path,
        },
        line_count,
    )


def _parse_status_change_spec(raw: str, default_changed_at: str) -> dict[str, str]:
    _validate_clean_text(raw, "--status-change")
    changed_at = default_changed_at
    body = raw
    m = RFC3339_SUFFIX_RE.search(raw)
    if m:
        changed_at = m.group(1)
        body = raw[: m.start()]
    parts = body.split(":", 3)
    if len(parts) != 4:
        raise RecordError(
            f"--status-change must have format OBJECTION_ID:FROM:TO:REASON[@UTC], got {raw!r}"
        )
    objection_id, from_status, to_status, reason = (p.strip() for p in parts)
    if not objection_id or not reason:
        raise RecordError(f"--status-change has empty objection_id or reason: {raw!r}")
    return {
        "objection_id": objection_id,
        "from_status": from_status,
        "to_status": to_status,
        "reason": reason,
        "changed_at": changed_at,
    }


def _parse_objection_check_spec(raw: str) -> tuple[str, str]:
    _validate_clean_text(raw, "--objection-check")
    if ":" not in raw:
        raise RecordError(
            f"--objection-check must have format OBJECTION_ID:CHECK_TEXT, got {raw!r}"
        )
    oid_raw, check_raw = raw.split(":", 1)
    oid = oid_raw.strip()
    check_text = check_raw.strip()
    if not (oid and pv.ID_RE.fullmatch(oid)):
        raise RecordError(f"--objection-check has invalid objection id: {oid!r}")
    if not pv._is_non_empty_str(check_text):
        raise RecordError(f"--objection-check for {oid!r} requires non-empty check text")
    return oid, check_text


def _emit_result(payload: dict[str, Any], *, as_json: bool) -> int:
    if not payload.get("ok"):
        if "errors" not in payload:
            errs: list[str] = []
            if payload.get("error"):
                errs.append(str(payload["error"]))
            for v_err in payload.get("validation", {}).get("errors", []):
                if v_err not in errs:
                    errs.append(str(v_err))
            payload["errors"] = errs

    warnings_list: list[str] = list(payload.get("warnings", []))
    if warnings_list and "warning" not in payload:
        payload["warning"] = "; ".join(warnings_list)

    if as_json:
        print(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True))
        for w in warnings_list:
            print(_safe_text_for_stderr(f"WARN: {w}"), file=sys.stderr)
        for sup in payload.get("superseded_receipts", []):
            print(
                _safe_text_for_stderr(
                    f"NOTE: superseded {sup['field']} receipt "
                    f"{sup['previous'].get('receipt_id')!r} -> {sup['new'].get('receipt_id')!r}"
                ),
                file=sys.stderr,
            )
    else:
        if payload["ok"]:
            cmd = payload.get("command", "pollard_record")
            rec_path = payload.get("record_path", "")
            val = payload.get("validation", {})
            acc = val.get("accounting", {})
            print(
                f"{cmd}: PASS -> {rec_path} "
                f"(schema={val.get('schema_version')}, "
                f"sources_verified={val.get('sources_verified')}, "
                f"claims={acc.get('claim_count', 0)}, "
                f"distinct_evidence_origins={acc.get('distinct_evidence_origins', 0)})"
            )
            for w in warnings_list:
                print(_safe_text_for_stderr(f"  WARN: {w}"), file=sys.stderr)
            for w in val.get("warnings", []):
                print(_safe_text_for_stderr(f"  WARN: {w}"), file=sys.stderr)
            for sup in payload.get("superseded_receipts", []):
                print(
                    _safe_text_for_stderr(
                        f"  NOTE: superseded {sup['field']} receipt "
                        f"{sup['previous'].get('receipt_id')!r} -> {sup['new'].get('receipt_id')!r}"
                    ),
                    file=sys.stderr,
                )
        else:
            print(
                _safe_text_for_stderr(f"ERROR: {payload.get('error', 'validation failed')}"),
                file=sys.stderr,
            )
            for err in payload.get("validation", {}).get("errors", []):
                print(_safe_text_for_stderr(f"  ERR:  {err}"), file=sys.stderr)
    return 0 if payload["ok"] else 1


def _cmd_init(args: argparse.Namespace) -> int:
    _validate_clean_path_arg(args.out_dir, "--out-dir")
    _validate_clean_path_arg(args.record, "--record")
    _validate_clean_path_arg(args.brief, "--brief")
    _validate_clean_path_arg(args.sources_root, "--sources-root")
    _validate_clean_path_arg(args.git_root, "--git-root")

    # Sanitize all CLI text inputs (P3-11) before touching disk.
    _validate_clean_text(args.id, "--id")
    _validate_clean_text(args.owner, "--owner")
    _validate_clean_text(args.question, "--question")
    _validate_optional_clean_text(args.as_of, "--as-of")
    _validate_optional_clean_text(args.insight_ref, "--insight-ref")
    _validate_optional_clean_text(args.claim, "--claim")
    _validate_optional_clean_text(args.recommendation, "--recommendation")
    _validate_optional_clean_text(args.prediction, "--prediction")
    _validate_optional_clean_text(args.falsifier, "--falsifier")
    _validate_optional_clean_text(args.check_by, "--check-by")
    if args.check_by is not None and pv._parse_iso_date(args.check_by) is None:
        raise RecordError(
            f"--check-by: must be a real calendar date in strict YYYY-MM-DD format, got {args.check_by!r}"
        )
    _validate_optional_clean_text(args.next_check, "--next-check")
    _validate_optional_clean_text(args.next_check_owner, "--next-check-owner")
    _validate_clean_text(args.next_check_cost, "--next-check-cost")
    _validate_optional_clean_text(args.origin_id, "--origin-id")
    _validate_optional_clean_text(args.decision_status, "--decision-status")
    _validate_optional_clean_text(args.decided_by, "--decided-by")
    _validate_optional_clean_text(args.decision_receipt_id, "--decision-receipt-id")
    _validate_optional_clean_text(args.decided_at, "--decided-at")
    _validate_optional_clean_text(args.decision_authority, "--decision-authority")
    _validate_optional_clean_text(args.decision_evidence_ref, "--decision-evidence-ref")
    for lim in args.limit or ():
        _validate_clean_text(lim, "--limit")
    for item in args.git_repos or ():
        _validate_clean_text(item, "--git-repos")

    # P3-3: never self-cite brief.md; require >= 1 explicit external source.
    if not args.source_file and not args.git_source:
        raise RecordError(
            "init requires at least one pinned external source via --source-file or "
            "--git-source/--source-git (brief.md is never self-cited as evidence)"
        )

    out_dir: Path = args.out_dir
    record_path: Path = args.record if args.record is not None else (out_dir / "record.json")
    brief_path: Path = args.brief if args.brief is not None else (out_dir / "brief.md")

    existing_record_mode = _check_safe_output_path(record_path, allow_existing=args.force)
    existing_brief_mode = _check_safe_output_path(brief_path, allow_existing=args.force)
    _check_parent_creatable(record_path)
    _check_parent_creatable(brief_path)

    # P3-9: reject identical resolved --record and --brief paths before creating any files.
    rec_resolved_target = record_path.resolve(strict=False)
    brief_resolved_target = brief_path.resolve(strict=False)
    if rec_resolved_target == brief_resolved_target:
        raise RecordError(
            f"--record and --brief must not resolve to the same file: {rec_resolved_target}"
        )

    rec_dir_resolved = rec_resolved_target.parent
    brief_parent_resolved = brief_resolved_target.parent
    if not brief_parent_resolved.is_relative_to(rec_dir_resolved):
        raise RecordError(
            f"--brief path {brief_path} must reside inside record directory {record_path.parent}"
        )
    brief_rel = brief_resolved_target.relative_to(rec_dir_resolved).as_posix()
    brief_rel_errs: list[str] = []
    if pv._validate_relative_path(brief_rel, "--brief", brief_rel_errs, allow_dot=False) is None:
        raise RecordError("; ".join(brief_rel_errs))

    git_repos, git_repos_err = pv._parse_git_repos_args(args.git_repos)
    if git_repos_err is not None:
        raise RecordError(git_repos_err)
    if args.git_root is not None and not os.path.isdir(args.git_root):
        raise RecordError(f"--git-root is not an existing directory: {args.git_root}")
    if args.sources_root is not None and not os.path.isdir(args.sources_root):
        raise RecordError(f"--sources-root is not an existing directory: {args.sources_root}")

    as_of = args.as_of if args.as_of is not None else _format_utc(_utc_now())

    # 1-step post-decision receipt capture (5C alignment): if any decision flag is
    # provided, require a complete valid decision receipt and enforce decided_at <= as_of.
    init_decision: dict[str, str] | None = None
    init_decided_by: str | None = args.decided_by
    init_decision_evidence_ref: str | None = args.decision_evidence_ref
    any_decision_flag = any(
        val is not None
        for val in (
            args.decision_status,
            args.decided_by,
            args.decision_receipt_id,
            args.decided_at,
            args.decision_authority,
            args.decision_evidence_ref,
        )
    )
    if any_decision_flag:
        effective_authority = (
            args.decision_authority
            if args.decision_authority is not None
            else args.decided_by
        )
        missing_dec: list[str] = []
        if args.decision_status is None:
            missing_dec.append("--decision-status")
        if args.decision_receipt_id is None:
            missing_dec.append("--decision-receipt-id")
        if effective_authority is None:
            missing_dec.append("--decision-authority (or --decided-by)")
        if missing_dec:
            raise RecordError(
                f"incomplete decision receipt on init: missing {', '.join(missing_dec)}"
            )
        if not pv._is_non_empty_str(args.decision_status):
            raise RecordError("--decision-status: required non-empty string")
        if not pv._is_non_empty_str(args.decision_receipt_id):
            raise RecordError("--decision-receipt-id: required non-empty string")
        if not pv._is_non_empty_str(effective_authority):
            raise RecordError(
                "--decision-authority/--decided-by: required non-empty string"
            )
        if args.decided_by is not None and not pv._is_non_empty_str(args.decided_by):
            raise RecordError("--decided-by: must be a non-empty string when provided")
        if args.decision_evidence_ref is not None and not pv._is_non_empty_str(
            args.decision_evidence_ref
        ):
            raise RecordError(
                "--decision-evidence-ref: must be a non-empty string when provided"
            )
        decided_at = args.decided_at if args.decided_at is not None else as_of
        dec_dt = pv._parse_utc_rfc3339(decided_at)
        if dec_dt is None:
            raise RecordError(
                f"--decided-at: required strict RFC 3339 UTC timestamp, got {decided_at!r}"
            )
        as_of_dt = pv._parse_utc_rfc3339(as_of)
        if as_of_dt is not None and dec_dt > as_of_dt:
            raise RecordError(
                f"decision.decided_at ({decided_at!r}) cannot postdate record as_of ({as_of!r})"
            )
        init_decision = {
            "receipt_id": args.decision_receipt_id,
            "decided_at": decided_at,
            "status": args.decision_status,
            "authority": effective_authority,
        }

    claim_stmt = args.claim if args.claim is not None else _default_claim_statement(args.question)
    limits = list(args.limit) if args.limit else [DEFAULT_LIMIT]
    if args.recommendation is not None:
        recommendation_summary = args.recommendation
    elif init_decision is not None:
        recommendation_summary = (
            f"Ratified decision ({init_decision['status']}) recorded for {args.id}; "
            "track adoption and post-adoption outcome receipts."
        )
    else:
        recommendation_summary = (
            f"Pending recommendation for {args.id}; confirm limits and falsifier before deciding."
        )
    prediction = args.prediction if args.prediction is not None else DEFAULT_PREDICTION
    falsifier = args.falsifier if args.falsifier is not None else DEFAULT_FALSIFIER
    next_check_desc = (
        args.next_check if args.next_check is not None else DEFAULT_NEXT_CHECK_DESC
    )
    next_check_owner = (
        args.next_check_owner if args.next_check_owner is not None else args.owner
    )
    next_check_cost = args.next_check_cost

    # Pin explicit sources (local files and/or git blobs) with optional #Lstart[-Lend] ranges.
    sources: list[dict[str, Any]] = []
    supports: list[str] = []
    sources_summary: list[str] = []
    unranged_sources: list[str] = []
    declared_sources_root: str | None = None
    file_root_resolved: Path | None = None

    forbidden_self_paths = {brief_resolved_target, rec_resolved_target}

    if args.source_file:
        file_root = args.sources_root if args.sources_root is not None else rec_dir_resolved
        if not os.path.isdir(file_root):
            raise RecordError(
                f"--source-file requires an existing directory via --sources-root or existing output dir: {file_root}"
            )
        file_root_resolved = file_root.resolve(strict=True)
        if file_root_resolved.is_relative_to(rec_dir_resolved):
            rel_sr = file_root_resolved.relative_to(rec_dir_resolved).as_posix()
            declared_sources_root = rel_sr or "."
        for idx, raw_file_spec in enumerate(args.source_file, 1):
            rel_file, line_range = _split_source_line_range(raw_file_spec, "--source-file")
            sid = f"src-file-{idx}"
            oid = args.origin_id or f"doc:{args.id}"
            src_obj, line_count = _pin_local_source(
                rel_file,
                file_root_resolved,
                source_id=sid,
                origin_id=oid,
                assessment=f"Pinned local source {rel_file}.",
                forbidden_resolved_paths=forbidden_self_paths,
            )
            ptr = _format_support_pointer(sid, line_range, line_count, "--source-file")
            if line_range is None:
                unranged_sources.append(rel_file)
            sources.append(src_obj)
            supports.append(ptr)
            sources_summary.append(
                f"{_format_md_code(ptr)} -> {_format_md_code(rel_file)} ({_format_md_code('sha256:' + src_obj['sha256'][:12])})"
            )

    for idx, raw_git_spec in enumerate(args.git_source or (), 1):
        git_spec, line_range = _split_source_line_range(raw_git_spec, "--git-source")
        sid = f"src-git-{idx}"
        src_obj, line_count = _pin_git_source(
            git_spec,
            git_repos,
            args.git_root,
            source_id=sid,
            explicit_origin_id=args.origin_id,
        )
        ptr = _format_support_pointer(sid, line_range, line_count, "--git-source")
        if line_range is None:
            unranged_sources.append(f"{src_obj['git_repo']}:{src_obj['git_path']}")
        sources.append(src_obj)
        supports.append(ptr)
        sources_summary.append(
            f"{_format_md_code(ptr)} -> {_format_md_code(src_obj['git_repo'] + ':' + src_obj['git_path'] + '@' + src_obj['version'][:12])}"
        )

    # P2-2: never fabricate verified @L1-L5 citations when #Lstart-Lend is omitted.
    init_warnings: list[str] = []
    if unranged_sources:
        if args.evidence_kind is not None and args.evidence_kind != "unverified":
            raise RecordError(
                f"--evidence-kind {args.evidence_kind!r} requires explicit #L<start>[-L<end>] "
                f"line ranges on all sources; missing on: {', '.join(unranged_sources)}"
            )
        effective_evidence_kind = "unverified"
        init_warnings.append(
            f"omitted explicit #L<start>[-L<end>] line range on {', '.join(unranged_sources)}; "
            "cited @L1 placeholder with evidence_kind='unverified' — pass explicit #Lstart-Lend "
            "for direct_observation provenance"
        )
    else:
        effective_evidence_kind = (
            args.evidence_kind if args.evidence_kind is not None else "direct_observation"
        )

    brief_text = _render_brief_markdown(
        record_id=args.id,
        as_of=as_of,
        owner=args.owner,
        visibility=args.visibility,
        question=args.question,
        insight_ref=args.insight_ref,
        recommendation=recommendation_summary,
        claim_statement=claim_stmt,
        limits=limits,
        prediction=prediction,
        falsifier=falsifier,
        check_by=args.check_by,
        next_check_desc=next_check_desc,
        next_check_owner=next_check_owner,
        next_check_cost=next_check_cost,
        sources_summary=sources_summary,
        decision=init_decision,
        decided_by=init_decided_by,
        decision_evidence_ref=init_decision_evidence_ref,
    )

    record: dict[str, Any] = {
        "schema_version": pv.SCHEMA_VERSION_0_2,
        "id": args.id,
        "as_of": as_of,
        "owner": args.owner,
        "visibility": args.visibility,
        "question": args.question,
        "brief_ref": brief_rel,
    }
    if declared_sources_root is not None:
        record["sources_root"] = declared_sources_root
    if args.insight_ref is not None:
        record["insight_ref"] = args.insight_ref
    record.update(
        {
            "sources": sources,
            "claims": [
                {
                    "id": "CLM-1",
                    "statement": claim_stmt,
                    "kind": args.claim_kind,
                    "supports": supports,
                    "evidence_kind": effective_evidence_kind,
                    "limits": limits,
                }
            ],
            "recommendation": {
                "id": "REC-1",
                "summary": recommendation_summary,
                "claim_ids": ["CLM-1"],
            },
            "decision": init_decision,
            "experiment": {
                "prediction": prediction,
                "falsifier": falsifier,
                "owner": args.owner,
                **({"check_by": args.check_by} if args.check_by is not None else {}),
            },
            "next_checks": [
                {
                    "id": "CHK-1",
                    "description": next_check_desc,
                    "owner": next_check_owner,
                    "cost": next_check_cost,
                }
            ],
            "adoption": "UNKNOWN",
            "outcome": "UNKNOWN",
        }
    )

    serialized_record = json.dumps(record, indent=2) + "\n"

    # P3-8: stage and validate in an isolated temporary directory BEFORE creating any
    # output directories on disk so failed validation leaves zero orphaned dirs/files.
    with tempfile.TemporaryDirectory(prefix="pollard-init-") as stage_name:
        stage_dir = Path(stage_name)
        staged_brief = stage_dir / brief_rel
        staged_brief.parent.mkdir(parents=True, exist_ok=True)
        staged_brief.write_text(brief_text, encoding="utf-8")
        staged_record = stage_dir / record_path.name
        staged_record.write_text(serialized_record, encoding="utf-8")

        rc, report = _run_validator_cli(
            staged_record,
            sources_root=file_root_resolved,
            brief_root=stage_dir,
            git_root=args.git_root,
            git_repos_raw=args.git_repos,
        )
        if rc != 0 or not report.get("ok"):
            return _emit_result(
                {
                    "ok": False,
                    "command": "init",
                    "error": "pollard_validate.py rejected scaffolded record; no files written",
                    "validation": report,
                },
                as_json=args.json,
            )

    # Validation passed: now create target directories and atomically write with safe modes (P3-7).
    brief_mode = _resolve_write_mode(
        existing_brief_mode, visibility=args.visibility, in_place=False
    )
    record_mode = _resolve_write_mode(
        existing_record_mode, visibility=args.visibility, in_place=False
    )

    record_path.parent.mkdir(parents=True, exist_ok=True)
    brief_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(brief_path, brief_text, mode=brief_mode)
    try:
        _atomic_write_text(record_path, serialized_record, mode=record_mode)
    except BaseException:
        if existing_brief_mode is None:
            try:
                brief_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise

    final_rc, final_report = _run_validator_cli(
        record_path,
        sources_root=args.sources_root,
        brief_root=record_path.parent.resolve(strict=True),
        git_root=args.git_root,
        git_repos_raw=args.git_repos,
    )
    if final_rc != 0 or not final_report.get("ok"):
        return _emit_result(
            {
                "ok": False,
                "command": "init",
                "error": "post-write validation unexpectedly failed",
                "validation": final_report,
            },
            as_json=args.json,
        )

    result_payload: dict[str, Any] = {
        "ok": True,
        "command": "init",
        "record_path": str(record_path),
        "brief_path": str(brief_path),
        "schema_version": final_report.get("schema_version"),
        "validation": final_report,
    }
    if init_warnings:
        result_payload["warnings"] = init_warnings
    return _emit_result(result_payload, as_json=args.json)


def _apply_revision(
    *,
    command_name: str,
    record_path: Path,
    out_path: Path | None,
    in_place: bool,
    force: bool,
    supersede: bool,
    allow_without_decision: bool,
    allow_redecision_after_adoption: bool,
    as_of_arg: str | None,
    insight_ref: str | None,
    check_by: str | None = None,
    upgrade_to_0_2: bool,
    decision_receipt: dict[str, str] | None,
    adoption_receipt: dict[str, str] | None,
    outcome_receipt: dict[str, str] | None,
    status_change_specs: list[str],
    remove_settled: list[str],
    objection_check_specs: list[str],
    sources_root: Path | None,
    brief_root: Path | None,
    git_root: Path | None,
    git_repos_raw: list[str] | None,
    require_verified_sources: bool,
    as_json: bool,
) -> int:
    _validate_clean_path_arg(record_path, "record")
    _validate_clean_path_arg(out_path, "--out")
    _validate_clean_path_arg(sources_root, "--sources-root")
    _validate_clean_path_arg(brief_root, "--brief-root")
    _validate_clean_path_arg(git_root, "--git-root")

    # P3-11: sanitize all CLI text/receipt arguments before touching disk.
    _validate_optional_clean_text(as_of_arg, "--as-of")
    _validate_optional_clean_text(insight_ref, "--insight-ref")
    _validate_optional_clean_text(check_by, "--check-by")
    if check_by is not None and pv._parse_iso_date(check_by) is None:
        raise RecordError(
            f"--check-by: must be a real calendar date in strict YYYY-MM-DD format, got {check_by!r}"
        )
    for item in git_repos_raw or ():
        _validate_clean_text(item, "--git-repos")
    for oid in remove_settled:
        _validate_clean_text(oid, "--remove-settled")
    for receipt_label, receipt_obj in (
        ("decision", decision_receipt),
        ("adoption", adoption_receipt),
        ("outcome", outcome_receipt),
    ):
        if receipt_obj is not None:
            for k, v in receipt_obj.items():
                _validate_clean_text(v, f"{receipt_label}.{k}")

    if in_place and out_path is not None:
        raise RecordError("specify either --out or --in-place, not both")
    if not in_place and out_path is None:
        raise RecordError("either --out PATH or --in-place is required")
    target_path = record_path if in_place else out_path
    assert target_path is not None

    has_mutation = any(
        (
            decision_receipt is not None,
            adoption_receipt is not None,
            outcome_receipt is not None,
            insight_ref is not None,
            check_by is not None,
            upgrade_to_0_2,
            bool(status_change_specs),
            bool(remove_settled),
            bool(objection_check_specs),
        )
    )
    if not has_mutation:
        raise RecordError(
            "no revision change specified (provide decision, adoption, outcome, "
            "status-change, insight-ref, or upgrade flag)"
        )

    # P2-1: refuse silent overwrite of --out unless --force (or --in-place),
    # and reject non-regular targets even with --force.
    existing_target_mode = _check_safe_output_path(
        target_path, allow_existing=bool(in_place or force)
    )
    _check_parent_creatable(target_path)

    prev_record = pv.load_strict_json(record_path)
    if not isinstance(prev_record, dict):
        raise RecordError("baseline record must be a JSON object")

    prev_ver = prev_record.get("schema_version")
    if prev_ver not in pv.SUPPORTED_SCHEMA_VERSIONS:
        raise RecordError(f"unsupported baseline schema_version: {prev_ver!r}")

    # P3-4: reject no-op --upgrade-to-0-2 on records already at pollard/0.2.
    if upgrade_to_0_2 and prev_ver == pv.SCHEMA_VERSION_0_2:
        raise RecordError(
            "cannot apply --upgrade-to-0-2: baseline record is already at schema_version 'pollard/0.2'"
        )
    if objection_check_specs and not upgrade_to_0_2:
        raise RecordError(
            "--objection-check can only be supplied alongside --upgrade-to-0-2 "
            "when upgrading a pollard/0.1 record"
        )

    updated = copy.deepcopy(prev_record)
    new_as_of = _next_as_of(prev_record.get("as_of"), as_of_arg)
    updated["as_of"] = new_as_of

    if upgrade_to_0_2 and prev_ver == pv.SCHEMA_VERSION_0_1:
        updated["schema_version"] = pv.SCHEMA_VERSION_0_2
        claims = updated.get("claims")
        if isinstance(claims, list):
            for clm in claims:
                if isinstance(clm, dict):
                    clm.pop("confidence", None)

    if insight_ref is not None:
        updated["insight_ref"] = insight_ref

    if check_by is not None:
        exp_obj = updated.get("experiment")
        if not isinstance(exp_obj, dict):
            raise RecordError("baseline experiment is not an object")
        exp_obj["check_by"] = check_by

    superseded_receipts: list[dict[str, Any]] = []

    # P3-1: refuse silent receipt overwrite without --supersede.
    if decision_receipt is not None:
        prev_dec = prev_record.get("decision")
        dec = dict(decision_receipt)
        if not dec.get("decided_at"):
            dec["decided_at"] = new_as_of
        if prev_dec is not None:
            if not supersede:
                prev_id = prev_dec.get("receipt_id") if isinstance(prev_dec, dict) else prev_dec
                prev_st = prev_dec.get("status") if isinstance(prev_dec, dict) else None
                raise RecordError(
                    f"refusing to overwrite existing decision receipt "
                    f"(receipt_id={prev_id!r}, status={prev_st!r}) without --supersede"
                )
            superseded_receipts.append(
                {
                    "field": "decision",
                    "previous": prev_dec if isinstance(prev_dec, dict) else {"value": prev_dec},
                    "new": dec,
                }
            )
        updated["decision"] = dec

    if adoption_receipt is not None:
        prev_ad = prev_record.get("adoption")
        ad = dict(adoption_receipt)
        if not ad.get("observed_at"):
            ad["observed_at"] = new_as_of
        if prev_ad not in (None, "UNKNOWN"):
            if not supersede:
                prev_id = prev_ad.get("receipt_id") if isinstance(prev_ad, dict) else prev_ad
                prev_st = prev_ad.get("status") if isinstance(prev_ad, dict) else None
                raise RecordError(
                    f"refusing to overwrite existing adoption receipt "
                    f"(receipt_id={prev_id!r}, status={prev_st!r}) without --supersede"
                )
            superseded_receipts.append(
                {
                    "field": "adoption",
                    "previous": prev_ad if isinstance(prev_ad, dict) else {"value": prev_ad},
                    "new": ad,
                }
            )

        # P3-2: require existing decision before adoption unless explicitly overridden.
        eff_dec = updated.get("decision")
        if eff_dec is None and not allow_without_decision:
            raise RecordError(
                "cannot record adoption while decision is null "
                "(record a decision first, or pass --allow-without-decision for historical records)"
            )
        updated["adoption"] = ad

    # N-A / P3-2: enforce decision.decided_at <= adoption.observed_at whenever
    # record-decision, record-adoption, or revise produces both a non-null decision
    # and a non-"UNKNOWN" adoption (overrideable only via --allow-redecision-after-adoption
    # on record-decision / revise).
    if (
        decision_receipt is not None
        or adoption_receipt is not None
        or command_name in ("record-decision", "revise")
    ):
        eff_dec = updated.get("decision")
        eff_ad = updated.get("adoption")
        if isinstance(eff_dec, dict) and isinstance(eff_ad, dict):
            dec_dt = pv._parse_utc_rfc3339(eff_dec.get("decided_at"))
            ad_dt = pv._parse_utc_rfc3339(eff_ad.get("observed_at"))
            if dec_dt is not None and ad_dt is not None and dec_dt > ad_dt:
                if adoption_receipt is not None and decision_receipt is None and not allow_redecision_after_adoption:
                    raise RecordError(
                        f"adoption.observed_at ({eff_ad.get('observed_at')!r}) cannot predate "
                        f"decision.decided_at ({eff_dec.get('decided_at')!r})"
                    )
                if not allow_redecision_after_adoption:
                    raise RecordError(
                        f"decision.decided_at ({eff_dec.get('decided_at')!r}) cannot postdate "
                        f"adoption.observed_at ({eff_ad.get('observed_at')!r}) without "
                        "--allow-redecision-after-adoption"
                    )

    if outcome_receipt is not None:
        prev_out = prev_record.get("outcome")
        oc = dict(outcome_receipt)
        if not oc.get("observed_at"):
            oc["observed_at"] = new_as_of
        if prev_out not in (None, "UNKNOWN"):
            if not supersede:
                prev_id = prev_out.get("receipt_id") if isinstance(prev_out, dict) else prev_out
                prev_st = prev_out.get("status") if isinstance(prev_out, dict) else None
                raise RecordError(
                    f"refusing to overwrite existing outcome receipt "
                    f"(receipt_id={prev_id!r}, status={prev_st!r}) without --supersede"
                )
            superseded_receipts.append(
                {
                    "field": "outcome",
                    "previous": prev_out if isinstance(prev_out, dict) else {"value": prev_out},
                    "new": oc,
                }
            )
        updated["outcome"] = oc

    # Preserve existing status_changes[] strictly append-only.
    if status_change_specs:
        existing_changes = updated.get("status_changes")
        if existing_changes is None:
            changes_list: list[Any] = []
        elif isinstance(existing_changes, list):
            changes_list = list(existing_changes)
        else:
            raise RecordError("baseline status_changes is not an array")

        counter_updates: dict[str, str] = {}
        for spec in status_change_specs:
            entry = _parse_status_change_spec(spec, new_as_of)
            changes_list.append(entry)
            counter_updates[entry["objection_id"]] = entry["to_status"]

        updated["status_changes"] = changes_list
        claims = updated.get("claims")
        if isinstance(claims, list):
            for clm in claims:
                if not isinstance(clm, dict):
                    continue
                counters = clm.get("counter")
                if not isinstance(counters, list):
                    continue
                for ctr in counters:
                    if isinstance(ctr, dict) and ctr.get("id") in counter_updates:
                        ctr["status"] = counter_updates[ctr["id"]]

    if remove_settled:
        to_remove = set(remove_settled)
        claims = updated.get("claims")
        if isinstance(claims, list):
            for clm in claims:
                if not isinstance(clm, dict):
                    continue
                counters = clm.get("counter")
                if isinstance(counters, list):
                    clm["counter"] = [
                        ctr
                        for ctr in counters
                        if not (isinstance(ctr, dict) and ctr.get("id") in to_remove)
                    ]

    # P3-4: attach mandatory pollard/0.2 `check` text to open objections during --upgrade-to-0-2.
    if objection_check_specs:
        parsed_checks: dict[str, str] = {}
        for spec in objection_check_specs:
            oid, check_text = _parse_objection_check_spec(spec)
            if oid in parsed_checks:
                raise RecordError(f"duplicate --objection-check for objection id {oid!r}")
            parsed_checks[oid] = check_text

        matched_ids: set[str] = set()
        claims = updated.get("claims")
        if isinstance(claims, list):
            for clm in claims:
                if not isinstance(clm, dict):
                    continue
                counters = clm.get("counter")
                if not isinstance(counters, list):
                    continue
                for ctr in counters:
                    if isinstance(ctr, dict) and ctr.get("id") in parsed_checks:
                        cid = ctr["id"]
                        if ctr.get("check") is not None:
                            raise RecordError(
                                f"--objection-check cannot overwrite existing check on objection {cid!r}"
                            )
                        ctr["check"] = parsed_checks[cid]
                        matched_ids.add(cid)
        unmatched = sorted(set(parsed_checks.keys()) - matched_ids)
        if unmatched:
            raise RecordError(
                f"--objection-check references unknown or removed objection id(s): {', '.join(unmatched)}"
            )

    serialized = json.dumps(updated, indent=2) + "\n"
    target_mode = _resolve_write_mode(
        existing_target_mode,
        visibility=updated.get("visibility"),
        in_place=in_place,
    )

    # P3-8: never call mkdir(parents=True) before pollard_validate.py --previous succeeds.
    if target_path.parent.is_dir():
        fd, tmp_name = tempfile.mkstemp(
            dir=str(target_path.parent),
            prefix=f".{target_path.name}.",
            suffix=".tmp",
        )
        tmp_path: Path | None = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(serialized.encode("utf-8"))
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp_path, target_mode)

            rc, report = _run_validator_cli(
                tmp_path,
                previous_path=record_path,
                sources_root=sources_root,
                brief_root=brief_root,
                git_root=git_root,
                git_repos_raw=git_repos_raw,
            )
            if rc != 0 or not report.get("ok"):
                return _emit_result(
                    {
                        "ok": False,
                        "command": command_name,
                        "error": "pollard_validate.py --previous rejected revision; target file unchanged",
                        "validation": report,
                    },
                    as_json=as_json,
                )
            if require_verified_sources and not report.get("sources_verified"):
                return _emit_result(
                    {
                        "ok": False,
                        "command": command_name,
                        "error": "--require-verified-sources set but sources_verified=false; target file unchanged",
                        "validation": report,
                    },
                    as_json=as_json,
                )

            os.replace(tmp_path, target_path)
            tmp_path = None
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
    else:
        with tempfile.TemporaryDirectory(prefix="pollard-revise-") as stage_name:
            staged_path = Path(stage_name) / target_path.name
            staged_path.write_text(serialized, encoding="utf-8")
            rc, report = _run_validator_cli(
                staged_path,
                previous_path=record_path,
                sources_root=sources_root,
                brief_root=brief_root,
                git_root=git_root,
                git_repos_raw=git_repos_raw,
            )
            if rc != 0 or not report.get("ok"):
                return _emit_result(
                    {
                        "ok": False,
                        "command": command_name,
                        "error": "pollard_validate.py --previous rejected revision; target file unchanged",
                        "validation": report,
                    },
                    as_json=as_json,
                )
            if require_verified_sources and not report.get("sources_verified"):
                return _emit_result(
                    {
                        "ok": False,
                        "command": command_name,
                        "error": "--require-verified-sources set but sources_verified=false; target file unchanged",
                        "validation": report,
                    },
                    as_json=as_json,
                )
        target_path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(target_path, serialized, mode=target_mode)

    result_payload: dict[str, Any] = {
        "ok": True,
        "command": command_name,
        "record_path": str(target_path),
        "schema_version": report.get("schema_version"),
        "validation": report,
    }
    if superseded_receipts:
        result_payload["superseded_receipts"] = superseded_receipts
    return _emit_result(result_payload, as_json=as_json)


def _contains_surrogate(obj: Any) -> bool:
    """Return True if any string anywhere in obj contains an unpaired UTF-16 surrogate (iterative)."""
    stack: list[Any] = [obj]
    while stack:
        current = stack.pop()
        if isinstance(current, str):
            if any(0xD800 <= ord(ch) <= 0xDFFF for ch in current):
                return True
        elif isinstance(current, dict):
            for k, v in current.items():
                stack.append(k)
                stack.append(v)
        elif isinstance(current, list):
            stack.extend(current)
    return False


def _collect_due_candidate_files(paths: list[Path]) -> tuple[list[Path], int]:
    """Walk files and directories without following symlinks at any path component."""
    seen_files: dict[tuple[int, int], Path] = {}
    seen_dirs: set[tuple[int, int]] = set()
    skipped_unreadable = 0
    o_dir = getattr(os, "O_DIRECTORY", 0)
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    o_cloexec = getattr(os, "O_CLOEXEC", 0)

    def _record_file(key: tuple[int, int], path: Path) -> None:
        prev = seen_files.get(key)
        if prev is None or str(path) < str(prev):
            seen_files[key] = path

    def _visit_dir_fd(dir_fd: int, display_dir: Path) -> None:
        nonlocal skipped_unreadable
        try:
            with os.scandir(dir_fd) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            skipped_unreadable += 1
            return
        for entry in entries:
            try:
                if entry.is_symlink():
                    continue
                st = entry.stat(follow_symlinks=False)
            except OSError:
                skipped_unreadable += 1
                continue
            child_display = display_dir / entry.name
            if stat.S_ISDIR(st.st_mode):
                key = (st.st_dev, st.st_ino)
                if key in seen_dirs:
                    continue
                try:
                    sub_fd = os.open(
                        entry.name,
                        os.O_RDONLY | o_dir | o_nofollow | o_cloexec,
                        dir_fd=dir_fd,
                    )
                except OSError:
                    if not pv._lstat_is_symlink(entry.name, dir_fd=dir_fd):
                        skipped_unreadable += 1
                    continue
                try:
                    sub_st = os.fstat(sub_fd)
                    if not stat.S_ISDIR(sub_st.st_mode):
                        continue
                    sub_key = (sub_st.st_dev, sub_st.st_ino)
                    if sub_key not in seen_dirs:
                        seen_dirs.add(sub_key)
                        _visit_dir_fd(sub_fd, child_display)
                finally:
                    os.close(sub_fd)
            elif stat.S_ISREG(st.st_mode):
                if not entry.name.lower().endswith(".json"):
                    continue
                _record_file((st.st_dev, st.st_ino), child_display)

    for p in sorted(paths, key=str):
        _validate_clean_path_arg(p, "PATH")
        try:
            fd, st = pv._open_path_no_symlinks(p, want_dir=None)
        except pv.SymlinkPathError:
            continue
        except OSError:
            skipped_unreadable += 1
            continue
        try:
            if stat.S_ISDIR(st.st_mode):
                key = (st.st_dev, st.st_ino)
                if key not in seen_dirs:
                    seen_dirs.add(key)
                    _visit_dir_fd(fd, p)
            elif stat.S_ISREG(st.st_mode):
                _record_file((st.st_dev, st.st_ino), p)
        finally:
            os.close(fd)

    candidates = sorted(seen_files.values(), key=str)
    return candidates, skipped_unreadable


def _due_record_tiebreak_key(
    as_of_ns: tuple[datetime, int],
    rec: dict[str, Any],
    rec_path: Path,
    as_of_date: Any,
) -> tuple[tuple[datetime, int], int, str, str]:
    """Deterministic, input-order-independent ranking for revisions of the same record id.

    Preserves full 1..9-digit fractional-second RFC3339 precision. On conflicting
    equal timestamps, ranks fail-safely by due eligibility (due now > missing
    check_by > future check_by > undecided/closed) before canonical digest and path.
    """
    due_tier = 0
    if rec.get("decision") is not None and rec.get("outcome") == "UNKNOWN":
        exp = rec.get("experiment") or {}
        check_by = exp.get("check_by")
        if check_by is None:
            due_tier = 2
        else:
            check_by_date = pv._parse_iso_date(check_by)
            if check_by_date is not None and check_by_date <= as_of_date:
                due_tier = 3
            else:
                due_tier = 1
    canonical = json.dumps(rec, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return (as_of_ns, due_tier, digest, str(rec_path))


def _cmd_due(args: argparse.Namespace) -> int:
    _validate_optional_clean_text(args.as_of, "--as-of")
    if args.as_of is not None:
        as_of_date = pv._parse_iso_date(args.as_of)
        if as_of_date is None:
            raise RecordError(
                f"--as-of: must be a real calendar date in strict YYYY-MM-DD format, got {args.as_of!r}"
            )
        as_of_str = args.as_of
    else:
        as_of_date = _utc_now().date()
        as_of_str = as_of_date.isoformat()

    candidates, skipped_broken = _collect_due_candidate_files(list(args.paths))

    latest_by_id: dict[
        str, tuple[tuple[tuple[datetime, int], int, str, str], Path, dict[str, Any]]
    ] = {}

    for candidate in candidates:
        try:
            data = pv.load_strict_json(candidate, reject_symlinks=True)
        except pv.SymlinkPathError:
            continue
        except (pv.StrictJSONError, OSError, UnicodeError, ValueError, RuntimeError):
            skipped_broken += 1
            continue

        if not isinstance(data, dict):
            continue
        raw_schema = data.get("schema_version")
        if not (isinstance(raw_schema, str) and raw_schema.startswith("pollard/")):
            continue

        if _contains_surrogate(data):
            skipped_broken += 1
            continue

        report = pv.validate_record(data)
        if not report.get("ok"):
            skipped_broken += 1
            continue

        rec_id = data["id"]
        as_of_ns = pv._parse_utc_rfc3339_ns(data["as_of"])
        if as_of_ns is None:
            skipped_broken += 1
            continue

        rank = _due_record_tiebreak_key(as_of_ns, data, candidate, as_of_date)
        prev = latest_by_id.get(rec_id)
        if prev is None or rank > prev[0]:
            latest_by_id[rec_id] = (rank, candidate, data)

    due_items: list[dict[str, Any]] = []
    missing_items: list[dict[str, Any]] = []

    for rec_id in sorted(latest_by_id.keys()):
        _, rec_path, rec = latest_by_id[rec_id]
        if rec.get("decision") is None:
            continue
        if rec.get("outcome") != "UNKNOWN":
            continue

        exp = rec.get("experiment") or {}
        check_by = exp.get("check_by")
        entry = {
            "id": rec["id"],
            "owner": rec["owner"],
            "question": rec["question"],
            "check_by": check_by,
            "falsifier": exp.get("falsifier", ""),
            "path": str(rec_path),
        }
        if check_by is None:
            missing_items.append(entry)
        else:
            check_by_date = pv._parse_iso_date(check_by)
            if check_by_date is not None and check_by_date <= as_of_date:
                due_items.append(entry)

    due_items.sort(key=lambda item: (item["check_by"], item["id"], item["path"]))
    missing_items.sort(key=lambda item: (item["id"], item["path"]))

    payload: dict[str, Any] = {
        "ok": True,
        "command": "due",
        "as_of": as_of_str,
        "due": due_items,
        "missing_check_by": missing_items,
        "skipped_broken": skipped_broken,
    }
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True))
    else:
        print(
            _safe_text_for_stderr(
                f"due (as of {as_of_str}): {len(due_items)} due, "
                f"{len(missing_items)} missing check_by, "
                f"{skipped_broken} broken record{'s' if skipped_broken != 1 else ''} skipped"
            )
        )
        if due_items:
            print(f"\nDue ({len(due_items)}):")
            for item in due_items:
                print(
                    _safe_text_for_stderr(
                        f"- {item['id']} | owner: {item['owner']} | "
                        f"check_by: {item['check_by']} | path: {item['path']}"
                    )
                )
                print(_safe_text_for_stderr(f"  question: {item['question']}"))
                print(_safe_text_for_stderr(f"  falsifier: {item['falsifier']}"))
        if missing_items:
            print(f"\nMissing check_by ({len(missing_items)}):")
            for item in missing_items:
                print(
                    _safe_text_for_stderr(
                        f"- {item['id']} | owner: {item['owner']} | "
                        f"check_by: (none) | path: {item['path']}"
                    )
                )
                print(_safe_text_for_stderr(f"  question: {item['question']}"))
                print(_safe_text_for_stderr(f"  falsifier: {item['falsifier']}"))
    return 0


def _extract_optional_group(
    args: argparse.Namespace,
    *,
    group_name: str,
    required_map: dict[str, str],
    optional_map: dict[str, str],
) -> dict[str, str] | None:
    provided = {
        key: getattr(args, attr)
        for key, attr in {**required_map, **optional_map}.items()
        if getattr(args, attr) is not None
    }
    if not provided:
        return None
    missing = [key for key in required_map if key not in provided]
    if missing:
        raise RecordError(
            f"incomplete {group_name} receipt: missing {', '.join(missing)}"
        )
    return provided


def _add_common_validation_flags(sub: argparse.ArgumentParser) -> None:
    sub.add_argument("--sources-root", type=Path, default=None, help="Override sources_root for verification")
    sub.add_argument("--brief-root", type=Path, default=None, help="Root directory for brief_ref verification")
    sub.add_argument("--git-root", type=Path, default=None, help="Root directory containing local git repos")
    sub.add_argument(
        "--git-repos",
        action="append",
        default=None,
        metavar="NAME=PATH",
        help="Repeatable NAME=PATH local git repo mapping",
    )
    sub.add_argument(
        "--require-verified-sources",
        action="store_true",
        help="Fail closed unless validator reports sources_verified=true",
    )
    sub.add_argument("--json", action="store_true", help="Emit machine-readable JSON result")


def _add_common_revision_target_flags(sub: argparse.ArgumentParser) -> None:
    sub.add_argument("record", type=Path, help="Existing pollard/0.1 or pollard/0.2 JSON record")
    sub.add_argument("--out", type=Path, default=None, help="Output path for the new validated revision")
    sub.add_argument(
        "--in-place",
        action="store_true",
        help="Atomically replace the input record only after --previous validation passes",
    )
    sub.add_argument(
        "--force",
        action="store_true",
        help="Allow overwriting an existing regular --out file (non-regular files always rejected)",
    )
    sub.add_argument(
        "--supersede",
        action="store_true",
        help="Explicitly allow superseding an existing non-null/non-UNKNOWN receipt",
    )
    sub.add_argument("--as-of", default=None, help="Explicit strict RFC 3339 UTC timestamp for the new revision")
    sub.add_argument("--insight-ref", default=None, help="Link/update external Citadel/Beads/Autarch insight_ref")
    _add_common_validation_flags(sub)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Offline deterministic CLI helper for brief-first pollard/0.2 records."
    )
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    # init
    p_init = subparsers.add_parser(
        "init",
        help="Scaffold a 1-page Markdown brief + compact valid pollard/0.2 JSON appendix",
    )
    p_init.add_argument("--out-dir", type=Path, required=True, help="Target directory for brief.md and record.json")
    p_init.add_argument("--record", type=Path, default=None, help="Custom record JSON path (default: <out-dir>/record.json)")
    p_init.add_argument("--brief", type=Path, default=None, help="Custom brief Markdown path (default: <out-dir>/brief.md)")
    p_init.add_argument("--id", required=True, help="Stable record ID (^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$)")
    p_init.add_argument("--owner", required=True, help="Accountable role string (never a personal email or @handle)")
    p_init.add_argument("--question", required=True, help="Decision or research question")
    p_init.add_argument(
        "--visibility",
        default="internal",
        choices=sorted(pv.VISIBILITY_VALUES),
        help="Record visibility (default: internal)",
    )
    p_init.add_argument("--as-of", default=None, help="Explicit strict RFC 3339 UTC timestamp (default: current UTC)")
    p_init.add_argument("--insight-ref", default=None, help="Optional Citadel/Beads/Autarch Insight.ID reference")
    p_init.add_argument(
        "--decision-status",
        default=None,
        help="Optional 1-step post-decision receipt status (e.g., approved, deferred, rejected)",
    )
    p_init.add_argument(
        "--decided-by",
        default=None,
        help="Optional decision maker role (also satisfies decision.authority if --decision-authority is omitted)",
    )
    p_init.add_argument(
        "--decision-receipt-id",
        default=None,
        help="Optional external decision receipt ID (required if any --decision-* / --decided-* flag is set)",
    )
    p_init.add_argument(
        "--decided-at",
        default=None,
        help="Optional strict RFC 3339 UTC decision timestamp (defaults to as_of when decision flags are set; must be <= as_of)",
    )
    p_init.add_argument(
        "--decision-authority",
        default=None,
        help="Optional decision authority role or system (required unless --decided-by is set when recording a decision on init)",
    )
    p_init.add_argument(
        "--decision-evidence-ref",
        default=None,
        help="Optional contextual decision evidence reference rendered in brief.md",
    )
    p_init.add_argument("--claim", default=None, help="Initial atomic claim statement (<=280 chars, 1 sentence)")
    p_init.add_argument(
        "--claim-kind",
        default="fact",
        choices=sorted(pv.CLAIM_KINDS),
        help="Initial claim kind (default: fact)",
    )
    p_init.add_argument(
        "--evidence-kind",
        default=None,
        choices=sorted(pv.EVIDENCE_KINDS),
        help="Initial claim evidence_kind (default: direct_observation when all sources carry #Lstart-Lend, else unverified)",
    )
    p_init.add_argument("--limit", action="append", default=None, help="Repeatable qualification/limit string")
    p_init.add_argument("--recommendation", default=None, help="Recommendation summary")
    p_init.add_argument("--prediction", default=None, help="Experiment prediction")
    p_init.add_argument("--falsifier", default=None, help="Concrete experiment falsifier")
    p_init.add_argument(
        "--check-by",
        default=None,
        metavar="YYYY-MM-DD",
        help="Optional outcome check date (strict YYYY-MM-DD) recorded in experiment.check_by",
    )
    p_init.add_argument("--next-check", default=None, help="Initial next_checks[0].description")
    p_init.add_argument("--next-check-owner", default=None, help="Initial next_checks[0].owner role")
    p_init.add_argument("--next-check-cost", default="~2m local check", help="Initial next_checks[0].cost")
    p_init.add_argument("--sources-root", type=Path, default=None, help="Root directory for pinned local --source-file paths")
    p_init.add_argument(
        "--source-file",
        action="append",
        default=None,
        metavar="PATH[#L<start>[-L<end>]]",
        help="Repeatable relative local file to hash and pin with optional verified line range",
    )
    p_init.add_argument("--origin-id", default=None, help="Optional repo/document-level origin_id for pinned sources")
    p_init.add_argument("--git-root", type=Path, default=None, help="Root directory containing local git repos")
    p_init.add_argument(
        "--git-repos",
        action="append",
        default=None,
        metavar="NAME=PATH",
        help="Repeatable NAME=PATH local git repo mapping",
    )
    p_init.add_argument(
        "--git-source",
        "--source-git",
        dest="git_source",
        action="append",
        default=None,
        metavar="REPO:PATH[@COMMIT][#L<start>[-L<end>]]",
        help="Repeatable git source to hash and pin offline (COMMIT defaults to HEAD; append #Lstart-Lend for direct_observation)",
    )
    p_init.add_argument("--force", action="store_true", help="Allow overwriting existing regular brief.md / record.json")
    p_init.add_argument("--json", action="store_true", help="Emit machine-readable JSON result")

    # revise
    p_rev = subparsers.add_parser(
        "revise",
        help="Apply structured decision/adoption/outcome/status-change transitions with --previous validation",
    )
    _add_common_revision_target_flags(p_rev)
    p_rev.add_argument("--upgrade-to-0-2", action="store_true", help="Upgrade pollard/0.1 baseline to pollard/0.2")
    p_rev.add_argument(
        "--objection-check",
        action="append",
        default=[],
        metavar="OBJECTION_ID:CHECK_TEXT",
        help="Repeatable check text for open pollard/0.1 objections during --upgrade-to-0-2",
    )
    p_rev.add_argument(
        "--allow-without-decision",
        action="store_true",
        help="Allow recording adoption when decision is still null (historical records only)",
    )
    p_rev.add_argument(
        "--allow-redecision-after-adoption",
        action="store_true",
        help="Explicitly allow decision.decided_at to postdate adoption.observed_at (e.g., post-adoption re-decision)",
    )
    p_rev.add_argument("--decision-receipt-id", default=None)
    p_rev.add_argument("--decision-status", default=None)
    p_rev.add_argument("--decision-authority", default=None)
    p_rev.add_argument("--decided-at", default=None)
    p_rev.add_argument(
        "--check-by",
        default=None,
        metavar="YYYY-MM-DD",
        help="Set or update experiment.check_by (strict YYYY-MM-DD, pollard/0.2)",
    )
    p_rev.add_argument("--adoption-status", default=None, choices=sorted(pv.ADOPTION_STATUSES))
    p_rev.add_argument("--adoption-receipt-id", default=None)
    p_rev.add_argument("--adoption-evidence-ref", default=None)
    p_rev.add_argument("--adoption-observed-at", default=None)
    p_rev.add_argument("--outcome-status", default=None, choices=sorted(pv.OUTCOME_STATUSES))
    p_rev.add_argument("--outcome-receipt-id", default=None)
    p_rev.add_argument("--outcome-evidence-ref", default=None)
    p_rev.add_argument("--outcome-observed-at", default=None)
    p_rev.add_argument(
        "--status-change",
        action="append",
        default=[],
        metavar="OBJECTION_ID:FROM:TO:REASON[@UTC]",
        help="Append an objection status transition (preserves prior status_changes)",
    )
    p_rev.add_argument(
        "--remove-settled",
        action="append",
        default=[],
        metavar="OBJECTION_ID",
        help="Remove a terminally settled counter from claims[].counter[]",
    )

    # record-decision
    p_dec = subparsers.add_parser(
        "record-decision",
        help="Attach a structured decision receipt (keeps adoption/outcome untouched)",
    )
    _add_common_revision_target_flags(p_dec)
    p_dec.add_argument("--receipt-id", required=True, help="External decision receipt ID (e.g., Citadel/Beads ID)")
    p_dec.add_argument("--status", required=True, help="Decision status (e.g., approved, deferred, rejected)")
    p_dec.add_argument("--authority", required=True, help="Decision authority role or system")
    p_dec.add_argument("--decided-at", default=None, help="RFC 3339 UTC timestamp (default: revision as_of)")
    p_dec.add_argument(
        "--check-by",
        default=None,
        metavar="YYYY-MM-DD",
        help="Optional outcome check date (strict YYYY-MM-DD) recorded in experiment.check_by (pollard/0.2)",
    )
    p_dec.add_argument(
        "--allow-redecision-after-adoption",
        action="store_true",
        help="Explicitly allow decision.decided_at to postdate an existing adoption.observed_at",
    )

    # record-adoption
    p_adopt = subparsers.add_parser(
        "record-adoption",
        help="Attach a verified adoption receipt (keeps outcome untouched)",
    )
    _add_common_revision_target_flags(p_adopt)
    p_adopt.add_argument("--status", required=True, choices=sorted(pv.ADOPTION_STATUSES))
    p_adopt.add_argument("--receipt-id", required=True, help="Verified adoption receipt ID")
    p_adopt.add_argument("--evidence-ref", required=True, help="Pinned PR/commit/deployment evidence reference")
    p_adopt.add_argument("--observed-at", default=None, help="RFC 3339 UTC timestamp (default: revision as_of)")
    p_adopt.add_argument(
        "--allow-without-decision",
        action="store_true",
        help="Allow recording adoption when decision is still null (historical records only)",
    )

    # record-outcome
    p_out = subparsers.add_parser(
        "record-outcome",
        help="Attach a verified post-adoption outcome receipt",
    )
    _add_common_revision_target_flags(p_out)
    p_out.add_argument("--status", required=True, choices=sorted(pv.OUTCOME_STATUSES))
    p_out.add_argument("--receipt-id", required=True, help="Verified outcome receipt ID")
    p_out.add_argument("--evidence-ref", required=True, help="Pinned evaluation/telemetry evidence reference")
    p_out.add_argument("--observed-at", default=None, help="RFC 3339 UTC timestamp (default: revision as_of)")

    # due
    p_due = subparsers.add_parser(
        "due",
        help="Read-only scan for decided records with UNKNOWN outcome that are due or missing check_by",
    )
    p_due.add_argument(
        "paths",
        nargs="+",
        type=Path,
        metavar="PATH",
        help="One or more Pollard record files or folders to search (symlinks are not followed)",
    )
    p_due.add_argument(
        "--as-of",
        default=None,
        metavar="YYYY-MM-DD",
        help="Cutoff date in strict YYYY-MM-DD format (default: today UTC)",
    )
    p_due.add_argument("--json", action="store_true", help="Emit machine-readable JSON result")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    as_json = getattr(args, "json", False)
    command_name = str(getattr(args, "subcommand", "pollard_record"))

    try:
        if args.subcommand == "init":
            return _cmd_init(args)

        if args.subcommand == "due":
            return _cmd_due(args)

        if args.subcommand == "revise":
            decision = _extract_optional_group(
                args,
                group_name="decision",
                required_map={
                    "receipt_id": "decision_receipt_id",
                    "status": "decision_status",
                    "authority": "decision_authority",
                },
                optional_map={"decided_at": "decided_at"},
            )
            adoption = _extract_optional_group(
                args,
                group_name="adoption",
                required_map={
                    "status": "adoption_status",
                    "receipt_id": "adoption_receipt_id",
                    "evidence_ref": "adoption_evidence_ref",
                },
                optional_map={"observed_at": "adoption_observed_at"},
            )
            outcome = _extract_optional_group(
                args,
                group_name="outcome",
                required_map={
                    "status": "outcome_status",
                    "receipt_id": "outcome_receipt_id",
                    "evidence_ref": "outcome_evidence_ref",
                },
                optional_map={"observed_at": "outcome_observed_at"},
            )
            return _apply_revision(
                command_name="revise",
                record_path=args.record,
                out_path=args.out,
                in_place=args.in_place,
                force=args.force,
                supersede=args.supersede,
                allow_without_decision=args.allow_without_decision,
                allow_redecision_after_adoption=args.allow_redecision_after_adoption,
                as_of_arg=args.as_of,
                insight_ref=args.insight_ref,
                check_by=args.check_by,
                upgrade_to_0_2=args.upgrade_to_0_2,
                decision_receipt=decision,
                adoption_receipt=adoption,
                outcome_receipt=outcome,
                status_change_specs=list(args.status_change),
                remove_settled=list(args.remove_settled),
                objection_check_specs=list(args.objection_check),
                sources_root=args.sources_root,
                brief_root=args.brief_root,
                git_root=args.git_root,
                git_repos_raw=args.git_repos,
                require_verified_sources=args.require_verified_sources,
                as_json=as_json,
            )

        if args.subcommand == "record-decision":
            decision = {
                "receipt_id": args.receipt_id,
                "status": args.status,
                "authority": args.authority,
            }
            if args.decided_at is not None:
                decision["decided_at"] = args.decided_at
            return _apply_revision(
                command_name="record-decision",
                record_path=args.record,
                out_path=args.out,
                in_place=args.in_place,
                force=args.force,
                supersede=args.supersede,
                allow_without_decision=False,
                allow_redecision_after_adoption=args.allow_redecision_after_adoption,
                as_of_arg=args.as_of,
                insight_ref=args.insight_ref,
                check_by=args.check_by,
                upgrade_to_0_2=False,
                decision_receipt=decision,
                adoption_receipt=None,
                outcome_receipt=None,
                status_change_specs=[],
                remove_settled=[],
                objection_check_specs=[],
                sources_root=args.sources_root,
                brief_root=args.brief_root,
                git_root=args.git_root,
                git_repos_raw=args.git_repos,
                require_verified_sources=args.require_verified_sources,
                as_json=as_json,
            )

        if args.subcommand == "record-adoption":
            adoption = {
                "status": args.status,
                "receipt_id": args.receipt_id,
                "evidence_ref": args.evidence_ref,
            }
            if args.observed_at is not None:
                adoption["observed_at"] = args.observed_at
            return _apply_revision(
                command_name="record-adoption",
                record_path=args.record,
                out_path=args.out,
                in_place=args.in_place,
                force=args.force,
                supersede=args.supersede,
                allow_without_decision=args.allow_without_decision,
                allow_redecision_after_adoption=False,
                as_of_arg=args.as_of,
                insight_ref=args.insight_ref,
                check_by=None,
                upgrade_to_0_2=False,
                decision_receipt=None,
                adoption_receipt=adoption,
                outcome_receipt=None,
                status_change_specs=[],
                remove_settled=[],
                objection_check_specs=[],
                sources_root=args.sources_root,
                brief_root=args.brief_root,
                git_root=args.git_root,
                git_repos_raw=args.git_repos,
                require_verified_sources=args.require_verified_sources,
                as_json=as_json,
            )

        if args.subcommand == "record-outcome":
            outcome = {
                "status": args.status,
                "receipt_id": args.receipt_id,
                "evidence_ref": args.evidence_ref,
            }
            if args.observed_at is not None:
                outcome["observed_at"] = args.observed_at
            return _apply_revision(
                command_name="record-outcome",
                record_path=args.record,
                out_path=args.out,
                in_place=args.in_place,
                force=args.force,
                supersede=args.supersede,
                allow_without_decision=False,
                allow_redecision_after_adoption=False,
                as_of_arg=args.as_of,
                insight_ref=args.insight_ref,
                check_by=None,
                upgrade_to_0_2=False,
                decision_receipt=None,
                adoption_receipt=None,
                outcome_receipt=outcome,
                status_change_specs=[],
                remove_settled=[],
                objection_check_specs=[],
                sources_root=args.sources_root,
                brief_root=args.brief_root,
                git_root=args.git_root,
                git_repos_raw=args.git_repos,
                require_verified_sources=args.require_verified_sources,
                as_json=as_json,
            )

        raise RecordError(f"unknown subcommand: {command_name}")
    except (
        RecordError,
        pv.StrictJSONError,
        OSError,
        subprocess.TimeoutExpired,
        UnicodeError,
        ValueError,
        RuntimeError,
    ) as exc:
        return _emit_result(
            {"ok": False, "command": command_name, "error": str(exc)},
            as_json=as_json,
        )


if __name__ == "__main__":
    raise SystemExit(main())
