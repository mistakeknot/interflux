"""Synthetic offline tests for pollard/0.2 schema, all 8 simplifications, and mutations.

All fixtures and temp git repositories are 100% synthetic (created inside pytest
tmp_path). Zero network calls, zero model invocations, zero private files.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "pollard_validate.py"
SPEC = ROOT / "docs" / "spec" / "contracts" / "pollard-0.2.md"

if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import pollard_validate as pv  # noqa: E402


def _write_file(root: Path, rel: str, text: str) -> tuple[Path, str]:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = text.encode("utf-8")
    target.write_bytes(raw)
    return target, hashlib.sha256(raw).hexdigest()


def _init_synth_git_repo(repo_dir: Path, files: dict[str, bytes]) -> tuple[str, dict[str, str]]:
    """Create a synthetic local git repo in tmp_path and return (commit_sha, {rel: sha256})."""
    repo_dir.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Synthetic Author",
        "GIT_AUTHOR_EMAIL": "synth@example.invalid",
        "GIT_COMMITTER_NAME": "Synthetic Committer",
        "GIT_COMMITTER_EMAIL": "synth@example.invalid",
        "GIT_TERMINAL_PROMPT": "0",
    }
    subprocess.run(["git", "init", "-q", str(repo_dir)], check=True, env=env)
    hashes: dict[str, str] = {}
    for rel, raw in files.items():
        dest = repo_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        hashes[rel] = hashlib.sha256(raw).hexdigest()
    subprocess.run(["git", "-C", str(repo_dir), "add", "-A"], check=True, env=env)
    subprocess.run(
        ["git", "-C", str(repo_dir), "commit", "-q", "-m", "synthetic fixture commit"],
        check=True,
        env=env,
    )
    sha = subprocess.run(
        ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    ).stdout.strip()
    return sha, hashes


def _base_v02_record(
    src_sha: str,
    *,
    with_counter: bool = True,
    brief_ref: str | None = "brief.md",
    sources_root: str | None = "sources",
    origin_id: str = "repo:synth/demo",
    extra_sources: list[dict] | None = None,
) -> dict:
    sources: list[dict] = [
        {
            "id": "src-doc-1",
            "uri": "notes/doc1.md",
            "origin_id": origin_id,
            "version": "v1",
            "sha256": src_sha,
            "assessment": "Synthetic benchmark log pinned at run time.",
        }
    ]
    if extra_sources:
        sources.extend(extra_sources)

    claim: dict = {
        "id": "CLM-1",
        "statement": "Lazy roster loading reduced median triage tokens by >50% on synthetic fixtures.",
        "kind": "fact",
        "supports": ["src-doc-1@L1-L3"],
        "evidence_kind": "reproduced_test",
        "limits": ["Measured only on synthetic 10-file diffs."],
    }
    if with_counter:
        claim["counter"] = [
            {
                "id": "OBJ-1",
                "summary": "Cross-domain diffs may trigger extra slice reads on cold cache.",
                "check": "Run 20 synthetic multi-domain diffs and record cold-cache slice reads.",
                "status": "open",
                "author": "reviewer-a",
                "model_family": "anthropic",
                "source_ref": "src-doc-1@L4",
            }
        ]

    rec: dict = {
        "schema_version": "pollard/0.2",
        "id": "pollard-v02-synth-001",
        "as_of": "2026-12-19T08:00:00Z",
        "owner": "pollard-lead",
        "visibility": "public",
        "question": "Does lazy-loading domain slices cut triage latency without missing P1 bugs?",
        "sources": sources,
        "claims": [claim],
        "recommendation": {
            "id": "REC-1",
            "summary": "Ship lazy roster slices behind a deterministic sync check.",
            "claim_ids": ["CLM-1"],
        },
        "decision": None,
        "experiment": {
            "prediction": "Median triage tokens stay <50% of baseline with 0 P1 escapes.",
            "falsifier": "Any P1 escape attributable to an unloaded slice or >10% human review time increase.",
            "owner": "pollard-lead",
            "status": "proposed",
        },
        "next_checks": [
            {
                "id": "CHK-1",
                "description": "Count active timer invocations in synthetic telemetry fixture.",
                "owner": "ops-steward",
                "cost": "~5s local read-only query",
            }
        ],
        "adoption": "UNKNOWN",
        "outcome": "UNKNOWN",
    }
    if brief_ref is not None:
        rec["brief_ref"] = brief_ref
    if sources_root is not None:
        rec["sources_root"] = sources_root
    return rec


def _next_rev(prev: dict, as_of: str = "2026-12-19T08:30:00Z") -> dict:
    nxt = copy.deepcopy(prev)
    nxt["as_of"] = as_of
    return nxt


def test_v02_spec_exists_and_registered():
    assert SPEC.is_file()
    readme = (ROOT / "docs" / "spec" / "README.md").read_text(encoding="utf-8")
    assert "contracts/pollard-0.2.md" in readme
    assert "contracts/pollard-0.1.md" in readme


# --- Improvement 1: Brief-first compact appendix (brief_ref) ---


def test_rule1_brief_ref_verified_and_path_confined(tmp_path: Path):
    _, sha = _write_file(
        tmp_path / "sources",
        "notes/doc1.md",
        "line 1\nline 2\nline 3\nline 4\n",
    )
    _write_file(tmp_path, "brief.md", "# Decision Brief\n\nOne-page synthetic summary.\n")

    rec = _base_v02_record(sha, brief_ref="brief.md", sources_root="sources")

    # Verified via --brief-root + declared sources_root
    r_ok = pv.validate_record(rec, record_dir=tmp_path, brief_root=tmp_path)
    assert r_ok["ok"] is True, r_ok["errors"]
    assert r_ok["schema_version"] == "pollard/0.2"
    assert r_ok["sources_verified"] is True
    assert r_ok["accounting"]["brief_verified"] is True
    assert r_ok["warnings"] == []

    # Verified via --sources-root fallback when --brief-root omitted
    _write_file(tmp_path / "sources", "brief.md", "# Brief in sources root\n")
    r_fb = pv.validate_record(rec, sources_root=tmp_path / "sources")
    assert r_fb["ok"] is True, r_fb["errors"]
    assert r_fb["accounting"]["brief_verified"] is True

    # Neither --brief-root nor --sources-root supplied -> warning, brief_verified=False
    r_unver = pv.validate_record(rec, record_dir=tmp_path)
    assert r_unver["ok"] is True, r_unver["errors"]
    assert r_unver["sources_verified"] is True
    assert r_unver["accounting"]["brief_verified"] is False
    assert any("brief_verified=false" in w for w in r_unver["warnings"])

    # Missing brief file fails when --brief-root is given
    rec_missing = _base_v02_record(sha, brief_ref="missing.md")
    r_miss = pv.validate_record(rec_missing, brief_root=tmp_path)
    assert r_miss["ok"] is False
    assert any("root.brief_ref: file not found" in e for e in r_miss["errors"])

    # Empty brief file fails
    _write_file(tmp_path, "empty.md", "   \n\t\n")
    rec_empty = _base_v02_record(sha, brief_ref="empty.md")
    assert any("brief file is empty" in e for e in pv.validate_record(rec_empty, brief_root=tmp_path)["errors"])

    # Invalid UTF-8 brief fails
    (tmp_path / "bin.md").write_bytes(b"\xff\xfe\xfd")
    rec_bin = _base_v02_record(sha, brief_ref="bin.md")
    assert any("not valid UTF-8" in e for e in pv.validate_record(rec_bin, brief_root=tmp_path)["errors"])

    # Path traversal, absolute path, external URI, NUL/surrogate, backslash, dot, symlink escape
    outside = tmp_path / "outside-brief.md"
    outside.write_text("# Secret outside\n", encoding="utf-8")
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    escape_link = sandbox / "escape.md"
    escape_link.symlink_to(outside)

    for bad_ref in (
        "../outside-brief.md",
        str(outside),
        "https://example.invalid/brief.md",
        "brief\x00.md",
        "brief\ud800.md",
        "sub\\brief.md",
        ".",
    ):
        r_bad = pv.validate_record(_base_v02_record(sha, brief_ref=bad_ref))
        assert r_bad["ok"] is False, bad_ref
        assert any("root.brief_ref" in e for e in r_bad["errors"]), bad_ref

    r_sym = pv.validate_record(_base_v02_record(sha, brief_ref="escape.md"), brief_root=sandbox)
    assert r_sym["ok"] is False
    assert any("escapes --brief-root" in e for e in r_sym["errors"])


# --- Improvement 2: One fact per claim ---


def test_rule2_one_fact_per_claim_deterministic_warnings(tmp_path: Path):
    _, sha = _write_file(tmp_path / "sources", "notes/doc1.md", "1\n2\n3\n4\n")

    # Single atomic facts (with decimals, filenames, abbreviations, backticked semicolons) -> 0 warnings
    clean_statements = [
        "Lazy roster loading reduced median triage tokens by >50% on synthetic fixtures.",
        "In Python 3.12, outputs.py hardcodes /srv/demo/path at L12 (e.g. v0.2 spec).",
        "The hook runs `chmod 0644; true` without touching state.db.",
    ]
    for stmt in clean_statements:
        rec = _base_v02_record(sha, brief_ref=None, sources_root=None)
        rec["claims"][0]["statement"] = stmt
        r = pv.validate_record(rec, sources_root=tmp_path / "sources")
        assert r["ok"] is True, r["errors"]
        assert r["warnings"] == [], (stmt, r["warnings"])

    # Multi-sentence, question+sentence, semicolon-chained, multiline, and >280 chars -> warning
    bundled_cases = [
        ("Server uses state.db. Hooks use plugin.db.", "multiple sentences"),
        ("Is the timer active? Yes, it fires every 15 minutes.", "multiple sentences"),
        ("Server uses state.db; hooks use plugin.db.", "semicolon-chained"),
        ("First bundled fact\nSecond bundled fact", "multiple lines"),
        ("A" * 281 + ".", "exceeds 280 chars"),
    ]
    for stmt, expected_reason in bundled_cases:
        rec = _base_v02_record(sha, brief_ref=None, sources_root=None)
        rec["claims"][0]["statement"] = stmt
        r = pv.validate_record(rec, sources_root=tmp_path / "sources")
        assert r["ok"] is True, r["errors"]
        assert any(expected_reason in w for w in r["warnings"]), (stmt, r["warnings"])


# --- Improvement 3: Optional decision-changing counter[] with mandatory check ---


def test_rule3_optional_counter_and_mandatory_check(tmp_path: Path):
    _, sha = _write_file(tmp_path / "sources", "notes/doc1.md", "1\n2\n3\n4\n")

    # Omitted counter, empty counter [], and null counter all pass in pollard/0.2
    rec_omitted = _base_v02_record(sha, with_counter=False, brief_ref=None)
    assert pv.validate_record(rec_omitted, record_dir=tmp_path)["ok"] is True

    rec_empty = _base_v02_record(sha, with_counter=False, brief_ref=None)
    rec_empty["claims"][0]["counter"] = []
    assert pv.validate_record(rec_empty, record_dir=tmp_path)["ok"] is True

    rec_null = _base_v02_record(sha, with_counter=False, brief_ref=None)
    rec_null["claims"][0]["counter"] = None
    assert pv.validate_record(rec_null, record_dir=tmp_path)["ok"] is True

    # Non-array counter fails closed
    rec_str = _base_v02_record(sha, with_counter=False, brief_ref=None)
    rec_str["claims"][0]["counter"] = "none"
    assert any("claims[0].counter: must be an array" in e for e in pv.validate_record(rec_str)["errors"])

    # Present counter WITHOUT check (or blank check) fails closed
    rec_no_check = _base_v02_record(sha, with_counter=True, brief_ref=None)
    del rec_no_check["claims"][0]["counter"][0]["check"]
    r_nc = pv.validate_record(rec_no_check, record_dir=tmp_path)
    assert r_nc["ok"] is False
    assert any("claims[0].counter[0].check" in e for e in r_nc["errors"])

    rec_blank_check = _base_v02_record(sha, with_counter=True, brief_ref=None)
    rec_blank_check["claims"][0]["counter"][0]["check"] = "   "
    assert pv.validate_record(rec_blank_check, record_dir=tmp_path)["ok"] is False


# --- Improvement 4: Drop confidence ---


def test_rule4_confidence_dropped_and_rejected_fail_closed(tmp_path: Path):
    _, sha = _write_file(tmp_path / "sources", "notes/doc1.md", "1\n2\n3\n4\n")

    for val in ("high", "medium", "low", "unknown", None):
        rec = _base_v02_record(sha, brief_ref=None)
        rec["claims"][0]["confidence"] = val
        r = pv.validate_record(rec, record_dir=tmp_path)
        assert r["ok"] is False
        assert any("claims[0].confidence" in e and "removed" in e for e in r["errors"])


# --- Improvement 5: Required repo/document-level origin_id ---


def test_rule5_origin_id_required_and_blocks_hash_inflation(tmp_path: Path):
    _, sha1 = _write_file(tmp_path / "sources", "notes/doc1.md", "file 1\nline 2\nline 3\nline 4\n")
    _, sha2 = _write_file(tmp_path / "sources", "notes/doc2.md", "file 2\nline 2\nline 3\nline 4\n")
    assert sha1 != sha2

    # Missing, null, empty, sha256, sha256:<hex>, uppercase, or unrelated 64-hex hash all fail
    for bad_oid in (
        None,
        "",
        "   ",
        sha1,
        f"sha256:{sha1}",
        sha1.upper(),
        f"SHA256:{sha1.upper()}",
        sha2,
        f"sha256:{sha2}",
    ):
        rec = _base_v02_record(sha1, brief_ref=None)
        if bad_oid is None:
            del rec["sources"][0]["origin_id"]
        else:
            rec["sources"][0]["origin_id"] = bad_oid
        r = pv.validate_record(rec, record_dir=tmp_path)
        assert r["ok"] is False, bad_oid
        assert any("sources[0].origin_id" in e for e in r["errors"]), bad_oid

    # Two different files from the same repo share origin_id -> 1 distinct evidence origin
    rec_same = _base_v02_record(
        sha1,
        brief_ref=None,
        origin_id="repo:synth/demo",
        extra_sources=[
            {
                "id": "src-doc-2",
                "uri": "notes/doc2.md",
                "origin_id": "repo:synth/demo",
                "version": "v1",
                "sha256": sha2,
                "assessment": "Second file in the same repo.",
            }
        ],
    )
    rec_same["claims"][0]["supports"] = ["src-doc-1@L1-L2", "src-doc-2@L1-L2"]
    r_same = pv.validate_record(rec_same, record_dir=tmp_path)
    assert r_same["ok"] is True, r_same["errors"]
    assert r_same["accounting"]["referenced_source_count"] == 2
    assert r_same["accounting"]["distinct_evidence_origins"] == 1


# --- Improvement 6: Declared sources_root inside record ---


def test_rule6_declared_sources_root_and_cli_override(tmp_path: Path):
    case_dir = tmp_path / "case-a"
    _, sha = _write_file(case_dir / "sources", "notes/doc1.md", "1\n2\n3\n4\n")
    rec = _base_v02_record(sha, brief_ref=None, sources_root="sources")
    rec_path = case_dir / "record.json"
    rec_path.write_text(json.dumps(rec, indent=2), encoding="utf-8")

    # CLI resolves record.sources_root relative to record.json's directory without --sources-root
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), str(rec_path), "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    out = json.loads(proc.stdout)
    assert out["ok"] is True
    assert out["sources_verified"] is True
    assert out["warnings"] == []

    # Declared sources_root="." resolves to record_dir itself
    flat_dir = tmp_path / "case-flat"
    _, flat_sha = _write_file(flat_dir, "notes/doc1.md", "1\n2\n3\n4\n")
    rec_dot = _base_v02_record(flat_sha, brief_ref=None, sources_root=".")
    assert pv.validate_record(rec_dot, record_dir=flat_dir)["sources_verified"] is True

    # CLI --sources-root explicitly overrides record.sources_root
    override_dir = tmp_path / "override-sources"
    _, ov_sha = _write_file(override_dir, "notes/doc1.md", "1\n2\n3\n4\n")
    rec_ov = _base_v02_record(ov_sha, brief_ref=None, sources_root="nonexistent-subdir")
    rec_ov_path = case_dir / "record-ov.json"
    rec_ov_path.write_text(json.dumps(rec_ov), encoding="utf-8")
    proc_ov = subprocess.run(
        [sys.executable, str(SCRIPT), str(rec_ov_path), "--sources-root", str(override_dir), "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_ov.returncode == 0, proc_ov.stderr + proc_ov.stdout
    assert json.loads(proc_ov.stdout)["sources_verified"] is True

    # Traversal, absolute, external URI, NUL, backslash, missing dir, file, symlink escape all rejected
    outside_dir = tmp_path / "outside-dir"
    outside_dir.mkdir()
    _write_file(outside_dir, "notes/doc1.md", "1\n2\n3\n4\n")
    sym_dir = case_dir / "escape-sources"
    sym_dir.symlink_to(outside_dir)

    for bad_sr in (
        "../outside-dir",
        str(outside_dir),
        "https://example.invalid/sources",
        "sources\x00bad",
        "a\\b",
    ):
        r_bad = pv.validate_record(_base_v02_record(sha, brief_ref=None, sources_root=bad_sr), record_dir=case_dir)
        assert r_bad["ok"] is False, bad_sr
        assert any("root.sources_root" in e for e in r_bad["errors"]), bad_sr

    r_sym = pv.validate_record(_base_v02_record(sha, brief_ref=None, sources_root="escape-sources"), record_dir=case_dir)
    assert r_sym["ok"] is False
    assert any("escapes record directory" in e for e in r_sym["errors"])

    (case_dir / "not-a-dir.txt").write_text("file\n", encoding="utf-8")
    r_file = pv.validate_record(_base_v02_record(sha, brief_ref=None, sources_root="not-a-dir.txt"), record_dir=case_dir)
    assert r_file["ok"] is False
    assert any("not a directory" in e for e in r_file["errors"])


# --- Improvement 7: Git-commit direct verification ---


def test_rule7_git_commit_direct_verification_and_edge_cases(tmp_path: Path):
    git_root = tmp_path / "git-checkouts"
    repo_dir = git_root / "synth-repo"
    nested_repo = git_root / "org" / "nested-repo"

    commit_sha, hashes = _init_synth_git_repo(
        repo_dir,
        {
            "src/app.py": b"line 1\nline 2\nline 3\nline 4\n",
            "docs/ff.txt": b"a\x0cb\x0cc\x0cd\n",
            "docs/crlf.txt": b"l1\r\nl2\r\nl3\r\nl4",
        },
    )
    nested_sha, nested_hashes = _init_synth_git_repo(
        nested_repo,
        {"README.md": b"alpha\nbeta\ngamma\ndelta\n"},
    )

    def _git_record(
        *,
        git_repo: str = "synth-repo",
        git_path: str = "src/app.py",
        version: str = commit_sha,
        sha: str = hashes["src/app.py"],
    ) -> dict:
        rec = _base_v02_record(sha, brief_ref=None, sources_root=None)
        rec["sources"] = [
            {
                "id": "src-doc-1",
                "uri": f"https://example.invalid/synth-repo/blob/{version}/{git_path}",
                "origin_id": f"repo:{git_repo}",
                "version": version,
                "sha256": sha,
                "assessment": "Public synthetic git commit verified directly via cat-file.",
                "git_repo": git_repo,
                "git_path": git_path,
            }
        ]
        return rec

    # A. Direct verification via CLI --git-repos (zero snapshot copies!)
    rec = _git_record()
    rec_path = tmp_path / "git-record.json"
    rec_path.write_text(json.dumps(rec, indent=2), encoding="utf-8")
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            str(rec_path),
            "--git-repos",
            f"synth-repo={repo_dir}",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    out = json.loads(proc.stdout)
    assert out["ok"] is True
    assert out["sources_verified"] is True
    assert out["accounting"]["git_verified_source_count"] == 1
    assert out["warnings"] == []

    # B. Direct verification via --git-root (including nested org/nested-repo)
    r_root = pv.validate_record(rec, git_root=git_root)
    assert r_root["ok"] is True and r_root["sources_verified"] is True

    rec_nested = _git_record(
        git_repo="org/nested-repo",
        git_path="README.md",
        version=nested_sha,
        sha=nested_hashes["README.md"],
    )
    r_nested = pv.validate_record(rec_nested, git_root=git_root)
    assert r_nested["ok"] is True and r_nested["sources_verified"] is True

    # C. CRLF git blob hashes byte-for-byte (no newline mangling!) and counts 4 lines
    rec_crlf = _git_record(git_path="docs/crlf.txt", sha=hashes["docs/crlf.txt"])
    assert pv.validate_record(rec_crlf, git_repos={"synth-repo": repo_dir})["ok"] is True

    # D. Form-feed git blob has only 1 LF line -> out-of-range pointer fails!
    rec_ff = _git_record(git_path="docs/ff.txt", sha=hashes["docs/ff.txt"])
    r_ff = pv.validate_record(rec_ff, git_repos={"synth-repo": repo_dir})
    assert r_ff["ok"] is False
    assert any("exceeds src-doc-1 line count (1)" in e for e in r_ff["errors"])

    # E. Tampered sha256 fails closed
    rec_tampered = _git_record(sha="0" * 64)
    r_tamp = pv.validate_record(rec_tampered, git_repos={"synth-repo": repo_dir})
    assert r_tamp["ok"] is False
    assert r_tamp["sources_verified"] is False
    assert any("git blob sha256 mismatch" in e for e in r_tamp["errors"])

    # F. Out-of-range line pointer on valid git blob fails closed
    rec_oor = _git_record()
    rec_oor["claims"][0]["supports"] = ["src-doc-1@L1-L99"]
    r_oor = pv.validate_record(rec_oor, git_repos={"synth-repo": repo_dir})
    assert r_oor["ok"] is False
    assert any("exceeds src-doc-1 line count (4)" in e for e in r_oor["errors"])

    # G. Directory (tree object) instead of blob rejected
    rec_tree = _git_record(git_path="src")
    r_tree = pv.validate_record(rec_tree, git_repos={"synth-repo": repo_dir})
    assert r_tree["ok"] is False
    assert any("expected 'blob'" in e for e in r_tree["errors"])

    # H. Short/uppercase/non-hex commit SHA rejected; unpaired git_repo / git_path rejected
    for bad_ver in (commit_sha[:8], commit_sha.upper(), "HEAD", "main"):
        r_ver = pv.validate_record(_git_record(version=bad_ver), git_repos={"synth-repo": repo_dir})
        assert r_ver["ok"] is False, bad_ver
        assert any("40-character lowercase hex" in e for e in r_ver["errors"])

    rec_unpaired = _git_record()
    del rec_unpaired["sources"][0]["git_path"]
    assert any("must both be set together" in e for e in pv.validate_record(rec_unpaired)["errors"])

    # I. Traversal / control chars in git_path and git_repo rejected without subprocess crash
    for bad_gp in ("../secret.txt", "/etc/passwd", "./src/app.py", "src//app.py", "src\\app.py", "src/app\x00.py"):
        r_gp = pv.validate_record(_git_record(git_path=bad_gp), git_repos={"synth-repo": repo_dir})
        assert r_gp["ok"] is False, bad_gp
        assert any("git_path" in e for e in r_gp["errors"]), bad_gp

    for bad_gr in ("../escape", "/abs/repo", "-flag-repo", "a//b", "repo/"):
        r_gr = pv.validate_record(_git_record(git_repo=bad_gr), git_root=git_root)
        assert r_gr["ok"] is False, bad_gr
        assert any("git_repo" in e for e in r_gr["errors"]), bad_gr

    # J. Symlink escape under --git-root rejected
    outside_repo = tmp_path / "outside-repo"
    out_sha, out_hashes = _init_synth_git_repo(outside_repo, {"a.txt": b"1\n2\n3\n4\n"})
    (git_root / "escape-repo").symlink_to(outside_repo)
    rec_esc = _git_record(git_repo="escape-repo", git_path="a.txt", version=out_sha, sha=out_hashes["a.txt"])
    r_esc = pv.validate_record(rec_esc, git_root=git_root)
    assert r_esc["ok"] is False
    assert any("escapes --git-root" in e for e in r_esc["errors"])

    # K. Non-git directory cannot walk up into a parent git repository (GIT_CEILING_DIRECTORIES)
    not_a_repo = repo_dir / "sub_not_a_repo"
    not_a_repo.mkdir()
    r_ceil = pv.validate_record(rec, git_repos={"synth-repo": not_a_repo})
    assert r_ceil["ok"] is False
    assert any("git object not found" in e for e in r_ceil["errors"])

    # L. Mixed record: 1 git source + 1 private snapshot source
    mix_dir = tmp_path / "mixed-case"
    _, priv_sha = _write_file(mix_dir / "sources", "snapshots/host.txt", "h1\nh2\nh3\nh4\n")
    rec_mix = _base_v02_record(
        priv_sha,
        brief_ref=None,
        sources_root="sources",
        origin_id="doc:synth-host-check",
        extra_sources=[
            {
                "id": "src-git-1",
                "uri": f"https://example.invalid/synth-repo/blob/{commit_sha}/src/app.py",
                "origin_id": "repo:synth-repo",
                "version": commit_sha,
                "sha256": hashes["src/app.py"],
                "assessment": "Public commit.",
                "git_repo": "synth-repo",
                "git_path": "src/app.py",
            }
        ],
    )
    rec_mix["sources"][0]["uri"] = "https://internal.invalid/host-check"
    rec_mix["sources"][0]["snapshot_path"] = "snapshots/host.txt"
    rec_mix["claims"][0]["supports"] = ["src-doc-1@L1-L2", "src-git-1@L1-L2"]

    r_mix_both = pv.validate_record(rec_mix, record_dir=mix_dir, git_repos={"synth-repo": repo_dir})
    assert r_mix_both["ok"] is True, r_mix_both["errors"]
    assert r_mix_both["sources_verified"] is True
    assert r_mix_both["accounting"]["git_verified_source_count"] == 1
    assert r_mix_both["accounting"]["distinct_evidence_origins"] == 2

    # Partial verification (missing --git-repos) must report sources_verified=False + warning
    r_mix_only_disk = pv.validate_record(rec_mix, record_dir=mix_dir)
    assert r_mix_only_disk["ok"] is True
    assert r_mix_only_disk["sources_verified"] is False
    assert any("--git-repos/--git-root omitted" in w for w in r_mix_only_disk["warnings"])

    # Partial verification (missing --sources-root / record_dir) must report sources_verified=False + warning
    r_mix_only_git = pv.validate_record(rec_mix, git_repos={"synth-repo": repo_dir})
    assert r_mix_only_git["ok"] is True
    assert r_mix_only_git["sources_verified"] is False
    assert any("--sources-root omitted" in w for w in r_mix_only_git["warnings"])

    # M. Bad CLI --git-repos flags exit 2 cleanly
    for bad_flag in (
        "missing-equals",
        "bad/../name=/tmp",
        "-flag=/tmp",
        f"synth-repo={tmp_path / 'nope'}",
    ):
        proc_bad = subprocess.run(
            [sys.executable, str(SCRIPT), str(rec_path), f"--git-repos={bad_flag}", "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc_bad.returncode == 2, bad_flag
        assert json.loads(proc_bad.stdout)["ok"] is False


# --- Improvement 8: Mandatory limits[], falsifier, and explicit next_checks[] ---


def test_rule8_mandatory_limits_falsifier_and_next_checks(tmp_path: Path):
    _, sha = _write_file(tmp_path / "sources", "notes/doc1.md", "1\n2\n3\n4\n")

    # Empty limits[] is a hard ERROR in pollard/0.2
    rec_no_lim = _base_v02_record(sha, brief_ref=None)
    rec_no_lim["claims"][0]["limits"] = []
    r_nl = pv.validate_record(rec_no_lim, record_dir=tmp_path)
    assert r_nl["ok"] is False
    assert any("claims[0].limits: pollard/0.2 requires at least one" in e for e in r_nl["errors"])

    # Empty falsifier / prediction fail
    rec_no_fals = _base_v02_record(sha, brief_ref=None)
    rec_no_fals["experiment"]["falsifier"] = ""
    rec_no_fals["experiment"]["prediction"] = "  "
    errs_exp = pv.validate_record(rec_no_fals, record_dir=tmp_path)["errors"]
    assert any("experiment.falsifier" in e for e in errs_exp)
    assert any("experiment.prediction" in e for e in errs_exp)

    # Valid next_checks[] passes and reports count
    rec_ok = _base_v02_record(sha, brief_ref=None)
    r_ok = pv.validate_record(rec_ok, record_dir=tmp_path)
    assert r_ok["ok"] is True
    assert r_ok["accounting"]["next_check_count"] == 1

    # Omitted or empty next_checks[] passes
    rec_nc0 = _base_v02_record(sha, brief_ref=None)
    del rec_nc0["next_checks"]
    r_nc0 = pv.validate_record(rec_nc0, record_dir=tmp_path)
    assert r_nc0["ok"] is True
    assert r_nc0["accounting"]["next_check_count"] == 0

    # Invalid next_checks[] entries fail closed (duplicate id, @owner, missing cost, unknown key)
    rec_bad_nc = _base_v02_record(sha, brief_ref=None)
    rec_bad_nc["next_checks"] = [
        {"id": "CHK-1", "description": "Valid check.", "owner": "ops@example.invalid", "cost": ""},
        {"id": "CHK-1", "description": "Dup id.", "owner": "@handle", "cost": "low", "extra": 1},
    ]
    errs_nc = pv.validate_record(rec_bad_nc, record_dir=tmp_path)["errors"]
    assert any("next_checks[0].owner" in e for e in errs_nc)
    assert any("next_checks[0].cost" in e for e in errs_nc)
    assert any("next_checks[1].id: duplicate" in e for e in errs_nc)
    assert any("next_checks[1].owner" in e for e in errs_nc)
    assert any("next_checks[1].extra: unknown field" in e for e in errs_nc)


# --- Continuity across pollard/0.2 revisions & 0.1 <-> 0.2 compatibility ---


def test_v02_continuity_upgrade_and_downgrade_rejection(tmp_path: Path):
    _, sha = _write_file(tmp_path / "sources", "notes/doc1.md", "1\n2\n3\n4\n")
    v1 = _base_v02_record(sha, with_counter=True, brief_ref=None)

    # Settling and dropping the sole objection so counter becomes [] succeeds cleanly in pollard/0.2
    v2 = _next_rev(v1)
    v2["claims"][0]["counter"] = []
    v2["status_changes"] = [
        {
            "objection_id": "OBJ-1",
            "from_status": "open",
            "to_status": "addressed",
            "reason": "Multi-domain benchmark verified cold-cache overhead < 5%.",
            "changed_at": "2026-12-19T08:15:00Z",
        }
    ]
    r_v2 = pv.validate_record(v2, record_dir=tmp_path, previous=v1)
    assert r_v2["ok"] is True, r_v2["errors"]

    # Mutating counter[].check under the same objection ID fails closed
    v2_mut_check = _next_rev(v1)
    v2_mut_check["claims"][0]["counter"][0]["check"] = "Weakened check."
    r_mc = pv.validate_record(v2_mut_check, record_dir=tmp_path, previous=v1)
    assert r_mc["ok"] is False
    assert any("OBJ-1" in e and "check mutated" in e for e in r_mc["errors"])

    # Upgrading pollard/0.1 -> pollard/0.2 succeeds cleanly
    v1_01 = {
        "schema_version": "pollard/0.1",
        "id": "pollard-v02-synth-001",
        "as_of": "2026-12-19T07:00:00Z",
        "owner": "pollard-lead",
        "visibility": "public",
        "question": v1["question"],
        "sources": [
            {
                "id": "src-doc-1",
                "uri": "notes/doc1.md",
                "version": "v1",
                "sha256": sha,
                "assessment": "Baseline v0.1 source.",
            }
        ],
        "claims": [
            {
                "id": "CLM-1",
                "statement": v1["claims"][0]["statement"],
                "kind": "fact",
                "supports": ["src-doc-1@L1-L3"],
                "evidence_kind": "reproduced_test",
                "confidence": "high",
                "counter": [
                    {
                        "id": "OBJ-1",
                        "summary": v1["claims"][0]["counter"][0]["summary"],
                        "status": "open",
                        "author": "reviewer-a",
                        "model_family": "anthropic",
                        "source_ref": "src-doc-1@L4",
                    }
                ],
                "limits": ["Measured only on synthetic 10-file diffs."],
            }
        ],
        "recommendation": copy.deepcopy(v1["recommendation"]),
        "decision": None,
        "experiment": copy.deepcopy(v1["experiment"]),
        "adoption": "UNKNOWN",
        "outcome": "UNKNOWN",
    }
    assert pv.validate_record(v1, record_dir=tmp_path, previous=v1_01)["ok"] is True

    # Downgrading pollard/0.2 -> pollard/0.1 fails closed
    v2_down = copy.deepcopy(v1_01)
    v2_down["as_of"] = "2026-12-19T09:00:00Z"
    r_down = pv.validate_record(v2_down, sources_root=tmp_path / "sources", previous=v1)
    assert r_down["ok"] is False
    assert any("cannot downgrade schema_version" in e for e in r_down["errors"])


def test_v01_rejects_v02_only_fields_and_keeps_limits_warning(tmp_path: Path):
    _, sha = _write_file(tmp_path, "notes/doc1.md", "1\n2\n3\n4\n")
    v01 = {
        "schema_version": "pollard/0.1",
        "id": "pollard-v01-compat",
        "as_of": "2026-12-19T08:00:00Z",
        "owner": "pollard-lead",
        "visibility": "public",
        "question": "Does v0.1 remain strictly backward compatible?",
        "sources": [
            {
                "id": "src-1",
                "uri": "notes/doc1.md",
                "version": "v1",
                "sha256": sha,
                "assessment": "Synthetic log.",
            }
        ],
        "claims": [
            {
                "id": "CLM-1",
                "statement": "Sentence one. Sentence two; still allowed in v0.1 without warning.",
                "kind": "fact",
                "supports": ["src-1@L1-L2"],
                "evidence_kind": "reproduced_test",
                "confidence": "medium",
                "counter": [{"id": "OBJ-1", "summary": "Counter without check is valid in v0.1."}],
                "limits": [],
            }
        ],
        "recommendation": {"id": "REC-1", "summary": "Keep v0.1 intact.", "claim_ids": ["CLM-1"]},
        "decision": None,
        "experiment": {"prediction": "Tests pass.", "falsifier": "Any v0.1 test fails."},
        "adoption": "UNKNOWN",
        "outcome": "UNKNOWN",
    }
    r01 = pv.validate_record(v01, sources_root=tmp_path)
    assert r01["ok"] is True, r01["errors"]
    assert any("empty qualification list" in w for w in r01["warnings"])
    assert not any("bundles multiple facts" in w for w in r01["warnings"])
    assert "next_check_count" not in r01["accounting"]

    # Adding v0.2-only fields to a v0.1 record must fail closed
    v01_bad = copy.deepcopy(v01)
    v01_bad["brief_ref"] = "brief.md"
    v01_bad["sources_root"] = "."
    v01_bad["next_checks"] = []
    v01_bad["sources"][0]["git_repo"] = "synth"
    v01_bad["sources"][0]["git_path"] = "a.md"
    v01_bad["claims"][0]["counter"][0]["check"] = "run test"
    errs = pv.validate_record(v01_bad, sources_root=tmp_path)["errors"]
    for fld in (
        "root.brief_ref",
        "root.sources_root",
        "root.next_checks",
        "sources[0].git_repo",
        "sources[0].git_path",
        "claims[0].counter[0].check",
    ):
        assert any(fld in e for e in errs), (fld, errs)


# --- Explicit Mutation Suite Proving Every New Invariant Fails When Mutated ---


MUTATION_CASES = [
    ("brief_ref_traversal", lambda r: r.__setitem__("brief_ref", "../escape.md"), "error"),
    ("brief_ref_missing", lambda r: r.__setitem__("brief_ref", "missing.md"), "error"),
    ("sources_root_traversal", lambda r: r.__setitem__("sources_root", "../outside"), "error"),
    ("sources_root_absolute", lambda r: r.__setitem__("sources_root", "/tmp"), "error"),
    ("claim_confidence_readded", lambda r: r["claims"][0].__setitem__("confidence", "high"), "error"),
    ("claim_limits_emptied", lambda r: r["claims"][0].__setitem__("limits", []), "error"),
    ("counter_check_removed", lambda r: r["claims"][0]["counter"][0].pop("check"), "error"),
    ("counter_check_blank", lambda r: r["claims"][0]["counter"][0].__setitem__("check", "  "), "error"),
    ("origin_id_removed", lambda r: r["sources"][0].pop("origin_id"), "error"),
    ("origin_id_equals_sha256", lambda r: r["sources"][0].__setitem__("origin_id", r["sources"][0]["sha256"]), "error"),
    ("origin_id_prefixed_sha256", lambda r: r["sources"][0].__setitem__("origin_id", "sha256:" + r["sources"][0]["sha256"]), "error"),
    ("git_commit_short_sha", lambda r: r["sources"][1].__setitem__("version", r["sources"][1]["version"][:12]), "error"),
    ("git_blob_tampered_sha", lambda r: r["sources"][1].__setitem__("sha256", "a" * 64), "error"),
    ("git_path_traversal", lambda r: r["sources"][1].__setitem__("git_path", "../app.py"), "error"),
    ("git_repo_unpaired", lambda r: r["sources"][1].pop("git_path"), "error"),
    ("git_pointer_out_of_range", lambda r: r["claims"][0]["supports"].__setitem__(1, "src-git-1@L1-L99"), "error"),
    ("next_check_email_owner", lambda r: r["next_checks"][0].__setitem__("owner", "dev@example.invalid"), "error"),
    ("next_check_missing_cost", lambda r: r["next_checks"][0].pop("cost"), "error"),
    ("experiment_falsifier_blank", lambda r: r["experiment"].__setitem__("falsifier", ""), "error"),
    ("forbidden_numeric_score", lambda r: r.__setitem__("numeric_score", 0.99), "error"),
    ("bundled_two_sentences", lambda r: r["claims"][0].__setitem__("statement", "First fact. Second fact."), "warning"),
    ("bundled_semicolon", lambda r: r["claims"][0].__setitem__("statement", "Fact A; fact B."), "warning"),
    ("bundled_over_280_chars", lambda r: r["claims"][0].__setitem__("statement", "X" * 285 + "."), "warning"),
]


@pytest.mark.parametrize("name,mutate,expected_mode", MUTATION_CASES, ids=[c[0] for c in MUTATION_CASES])
def test_pollard_v0_2_invariant_mutations(tmp_path: Path, name: str, mutate, expected_mode: str):
    case_dir = tmp_path / "case"
    _, snap_sha = _write_file(case_dir / "sources", "notes/doc1.md", "1\n2\n3\n4\n")
    _write_file(case_dir, "brief.md", "# Brief\n\nSynthetic 1-page brief.\n")
    repo_dir = tmp_path / "repo"
    commit_sha, hashes = _init_synth_git_repo(repo_dir, {"src/app.py": b"a\nb\nc\nd\n"})

    baseline = _base_v02_record(
        snap_sha,
        brief_ref="brief.md",
        sources_root="sources",
        origin_id="doc:synth-log",
        extra_sources=[
            {
                "id": "src-git-1",
                "uri": f"https://example.invalid/repo/blob/{commit_sha}/src/app.py",
                "origin_id": "repo:synth-repo",
                "version": commit_sha,
                "sha256": hashes["src/app.py"],
                "assessment": "Public synthetic commit.",
                "git_repo": "synth-repo",
                "git_path": "src/app.py",
            }
        ],
    )
    baseline["claims"][0]["supports"] = ["src-doc-1@L1-L2", "src-git-1@L1-L2"]

    base_report = pv.validate_record(
        baseline,
        record_dir=case_dir,
        brief_root=case_dir,
        git_repos={"synth-repo": repo_dir},
    )
    assert base_report["ok"] is True, base_report["errors"]
    assert base_report["sources_verified"] is True
    assert base_report["accounting"]["brief_verified"] is True
    assert base_report["warnings"] == []

    mutated = copy.deepcopy(baseline)
    mutate(mutated)
    mut_report = pv.validate_record(
        mutated,
        record_dir=case_dir,
        brief_root=case_dir,
        git_repos={"synth-repo": repo_dir},
    )
    if expected_mode == "error":
        assert mut_report["ok"] is False, f"mutation {name!r} unexpectedly passed"
        assert len(mut_report["errors"]) >= 1
    else:
        assert mut_report["ok"] is True, f"warning mutation {name!r} unexpectedly errored: {mut_report['errors']}"
        assert any("bundles multiple facts" in w for w in mut_report["warnings"]), f"mutation {name!r} produced no atomic-claim warning"


def test_v02_cli_readonly_strict_json_and_all_flags(tmp_path: Path):
    case_dir = tmp_path / "case"
    src_file, snap_sha = _write_file(case_dir / "sources", "notes/doc1.md", "1\n2\n3\n4\n")
    brief_file, _ = _write_file(case_dir, "brief.md", "# Brief\n\nSynthetic 1-page summary.\n")
    git_root = tmp_path / "git-root"
    commit_sha, hashes = _init_synth_git_repo(git_root / "synth-repo", {"src/app.py": b"a\nb\nc\nd\n"})

    rec = _base_v02_record(
        snap_sha,
        brief_ref="brief.md",
        sources_root="sources",
        origin_id="doc:synth-log",
        extra_sources=[
            {
                "id": "src-git-1",
                "uri": f"https://example.invalid/repo/blob/{commit_sha}/src/app.py",
                "origin_id": "repo:synth-repo",
                "version": commit_sha,
                "sha256": hashes["src/app.py"],
                "assessment": "Public synthetic commit.",
                "git_repo": "synth-repo",
                "git_path": "src/app.py",
            }
        ],
    )
    rec["claims"][0]["supports"] = ["src-doc-1@L1-L2", "src-git-1@L1-L2"]
    rec_path = case_dir / "record.json"
    rec_path.write_text(json.dumps(rec, indent=2), encoding="utf-8")

    before_rec = rec_path.read_bytes()
    before_src = src_file.read_bytes()
    before_brief = brief_file.read_bytes()

    # Human-readable CLI output with --brief-root and --git-root (sources_root comes from record)
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            str(rec_path),
            "--brief-root",
            str(case_dir),
            "--git-root",
            str(git_root),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "pollard/0.2 validation: PASS" in proc.stdout
    assert "sources_verified=false" not in proc.stdout
    assert proc.stderr == ""
    assert rec_path.read_bytes() == before_rec
    assert src_file.read_bytes() == before_src
    assert brief_file.read_bytes() == before_brief

    # CLI --previous with JSON null fails closed on v0.2
    null_prev = tmp_path / "prev-null.json"
    null_prev.write_text("null\n", encoding="utf-8")
    proc_null = subprocess.run(
        [sys.executable, str(SCRIPT), str(rec_path), "--previous", str(null_prev), "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_null.returncode == 1
    out_null = json.loads(proc_null.stdout)
    assert out_null["ok"] is False
    assert out_null["schema_version"] == "pollard/0.2"

    # Strict JSON failures (duplicate keys, Infinity) exit 2 cleanly with zero traceback
    for fname, body in (
        ("dup.json", '{"schema_version": "pollard/0.2", "schema_version": "pollard/0.2"}'),
        ("inf.json", '{"schema_version": "pollard/0.2", "x": Infinity}'),
    ):
        p = tmp_path / fname
        p.write_text(body, encoding="utf-8")
        proc_err = subprocess.run(
            [sys.executable, str(SCRIPT), str(p), "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc_err.returncode == 2
        assert "Traceback" not in proc_err.stderr
        assert json.loads(proc_err.stdout)["ok"] is False


# --- Round 2 Security & Contract Regression Suite (P1, P2-1..3, P3-1..7) ---


def _git_source_record(
    *,
    commit_sha: str,
    blob_sha: str,
    git_repo: str = "synth-repo",
    git_path: str = "src/app.py",
    origin_id: str | None = None,
    snapshot_path: str | None = None,
    sources_root: str | None = None,
    supports: list[str] | None = None,
) -> dict:
    src: dict = {
        "id": "src-doc-1",
        "uri": f"https://example.invalid/{git_repo}/blob/{commit_sha}/{git_path}",
        "origin_id": origin_id or f"repo:{git_repo}",
        "version": commit_sha,
        "sha256": blob_sha,
        "assessment": "Synthetic git commit fixture.",
        "git_repo": git_repo,
        "git_path": git_path,
    }
    if snapshot_path is not None:
        src["snapshot_path"] = snapshot_path
    rec = _base_v02_record(
        blob_sha,
        with_counter=False,
        brief_ref=None,
        sources_root=sources_root,
    )
    rec["sources"] = [src]
    if supports is not None:
        rec["claims"][0]["supports"] = supports
    return rec


def test_r2_p1_embedded_bare_repo_uploadpack_blocked_under_git_root(tmp_path: Path):
    """P1: Embedded bare repo with malicious promisor uploadpack fails closed with zero RCE."""
    git_root = tmp_path / "git-root"
    trusted = git_root / "trusted"
    _init_synth_git_repo(trusted, {"README.md": b"trusted\nline2\nline3\nline4\n"})

    evil_bare = trusted / "fixtures" / "evil"
    evil_bare.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "--bare", "-q", str(evil_bare)], check=True)
    pwn_marker = tmp_path / "pwned-rce-marker"
    (evil_bare / "config").write_text(
        "[core]\n"
        "\trepositoryformatversion = 1\n"
        "\tfilemode = true\n"
        "\tbare = true\n"
        "[extensions]\n"
        "\tpartialClone = origin\n"
        '[remote "origin"]\n'
        f"\turl = {evil_bare}\n"
        "\tpromisor = true\n"
        "\tpartialclonefilter = blob:none\n"
        f"\tuploadpack = sh -c 'touch {pwn_marker}'\n",
        encoding="utf-8",
    )

    rec = _git_source_record(
        commit_sha="1" * 40,
        blob_sha="2" * 64,
        git_repo="trusted/fixtures/evil",
        git_path="foo.txt",
        supports=["src-doc-1@L1"],
    )
    r = pv.validate_record(rec, git_root=git_root)
    assert r["ok"] is False
    assert r["sources_verified"] is False
    assert not pwn_marker.exists(), "P1 RCE triggered: uploadpack command executed!"
    assert any("non-bare git worktree" in e for e in r["errors"])

    # Defense-in-depth: even if explicitly passed via --git-repos, uploadpack still never executes
    r_explicit = pv.validate_record(
        rec, git_repos={"trusted/fixtures/evil": evil_bare}
    )
    assert r_explicit["ok"] is False
    assert not pwn_marker.exists(), "uploadpack executed via explicit --git-repos!"

    # Legitimate bare repo explicitly mapped via --git-repos with real commit still works
    src_repo = tmp_path / "src-work"
    legit_sha, legit_hashes = _init_synth_git_repo(
        src_repo, {"src/app.py": b"l1\nl2\nl3\nl4\n"}
    )
    legit_bare = tmp_path / "legit-mirror.git"
    subprocess.run(
        ["git", "clone", "--bare", "-q", str(src_repo), str(legit_bare)],
        check=True,
    )
    rec_bare = _git_source_record(
        commit_sha=legit_sha,
        blob_sha=legit_hashes["src/app.py"],
        git_repo="legit-mirror",
        git_path="src/app.py",
    )
    r_legit = pv.validate_record(rec_bare, git_repos={"legit-mirror": legit_bare})
    assert r_legit["ok"] is True, r_legit["errors"]
    assert r_legit["sources_verified"] is True


def test_r2_p1_partial_clone_zero_lazy_fetch_and_zero_writes(tmp_path: Path):
    """P1: Partial-clone missing blob fails closed with zero lazy fetches and zero .git/objects writes."""
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path / "home"),
        "GIT_AUTHOR_NAME": "Synthetic Author",
        "GIT_AUTHOR_EMAIL": "synth@example.invalid",
        "GIT_COMMITTER_NAME": "Synthetic Committer",
        "GIT_COMMITTER_EMAIL": "synth@example.invalid",
        "GIT_TERMINAL_PROMPT": "0",
    }
    (tmp_path / "home").mkdir()
    upstream = tmp_path / "upstream"
    commit_sha, hashes = _init_synth_git_repo(
        upstream,
        {
            "a.txt": b"a1\na2\na3\na4\n",
            "b.txt": b"b1\nb2\nb3\nb4\n",
        },
    )
    subprocess.run(
        ["git", "-C", str(upstream), "config", "uploadpack.allowFilter", "true"],
        check=True,
        env=env,
    )

    git_root = tmp_path / "git-root"
    git_root.mkdir()
    partial = git_root / "partial-repo"
    subprocess.run(
        [
            "git",
            "clone",
            "-q",
            "--no-checkout",
            "--filter=blob:none",
            f"file://{upstream}",
            str(partial),
        ],
        check=True,
        env=env,
    )

    def _object_snapshot(repo: Path) -> list[str]:
        obj_root = repo / ".git" / "objects"
        return sorted(
            str(p.relative_to(obj_root))
            for p in obj_root.rglob("*")
            if p.is_file()
        )

    before_objects = _object_snapshot(partial)
    rec = _git_source_record(
        commit_sha=commit_sha,
        blob_sha=hashes["b.txt"],
        git_repo="partial-repo",
        git_path="b.txt",
    )
    r = pv.validate_record(rec, git_root=git_root)
    after_objects = _object_snapshot(partial)

    assert r["ok"] is False
    assert r["sources_verified"] is False
    assert after_objects == before_objects, (
        f"partial clone wrote new objects via lazy fetch: "
        f"{set(after_objects) - set(before_objects)}"
    )


def test_r2_p2_1_inherited_git_env_vars_stripped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """P2-1: Inherited GIT_DIR / GIT_OBJECT_DIRECTORY / GIT_ALTERNATE_OBJECT_DIRECTORIES cannot spoof blobs."""
    real_repo = tmp_path / "real-repo"
    evil_repo = tmp_path / "evil-repo"
    real_sha, real_hashes = _init_synth_git_repo(
        real_repo, {"src/app.py": b"real1\nreal2\nreal3\nreal4\n"}
    )
    evil_sha, evil_hashes = _init_synth_git_repo(
        evil_repo, {"src/app.py": b"evil1\nevil2\nevil3\nevil4\n"}
    )

    rec_evil = _git_source_record(
        commit_sha=evil_sha,
        blob_sha=evil_hashes["src/app.py"],
        git_repo="synth-repo",
        git_path="src/app.py",
    )
    rec_real = _git_source_record(
        commit_sha=real_sha,
        blob_sha=real_hashes["src/app.py"],
        git_repo="synth-repo",
        git_path="src/app.py",
    )

    for env_key, env_val in (
        ("GIT_DIR", str(evil_repo / ".git")),
        ("GIT_OBJECT_DIRECTORY", str(evil_repo / ".git" / "objects")),
        ("GIT_ALTERNATE_OBJECT_DIRECTORIES", str(evil_repo / ".git" / "objects")),
    ):
        with monkeypatch.context() as mp:
            mp.setenv(env_key, env_val)
            r_spoof = pv.validate_record(rec_evil, git_repos={"synth-repo": real_repo})
            assert r_spoof["ok"] is False, f"{env_key} allowed spoofing commit from evil repo"
            assert r_spoof["sources_verified"] is False
            r_legit = pv.validate_record(rec_real, git_repos={"synth-repo": real_repo})
            assert r_legit["ok"] is True, f"{env_key} broke real repo verification: {r_legit['errors']}"


def test_r2_p2_2_snapshot_and_git_repo_without_git_flags_stays_unverified(tmp_path: Path):
    """P2-2: Source declaring git_repo+git_path alongside snapshot_path stays sources_verified=False without git flags."""
    repo_dir = tmp_path / "repo"
    content = b"line 1\nline 2\nline 3\nline 4\n"
    commit_sha, hashes = _init_synth_git_repo(repo_dir, {"src/app.py": content})
    case_dir = tmp_path / "case"
    _, snap_sha = _write_file(case_dir / "sources", "notes/app.py", content.decode("utf-8"))
    assert snap_sha == hashes["src/app.py"]

    rec = _git_source_record(
        commit_sha=commit_sha,
        blob_sha=snap_sha,
        git_repo="synth-repo",
        git_path="src/app.py",
        snapshot_path="notes/app.py",
        sources_root="sources",
    )

    # Without --git-repos / --git-root, snapshot verifies on disk, but git provenance is unverified!
    r_no_git = pv.validate_record(rec, record_dir=case_dir)
    assert r_no_git["ok"] is True, r_no_git["errors"]
    assert r_no_git["sources_verified"] is False
    assert any(
        "--git-repos/--git-root omitted" in w and "git provenance" in w
        for w in r_no_git["warnings"]
    ), r_no_git["warnings"]

    # With --git-repos AND record_dir, both snapshot and git provenance verify -> True
    r_both = pv.validate_record(rec, record_dir=case_dir, git_repos={"synth-repo": repo_dir})
    assert r_both["ok"] is True, r_both["errors"]
    assert r_both["sources_verified"] is True
    assert r_both["warnings"] == []


def test_r2_p2_3_oversized_git_blob_and_local_files_capped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """P2-3: Blobs and local snapshot/brief files >16 MiB fail closed without reading blob via cat-file -p."""
    oversized = b"A" * (17 * 1024 * 1024)
    repo_dir = tmp_path / "repo"
    commit_sha, hashes = _init_synth_git_repo(repo_dir, {"huge.txt": oversized})

    git_calls: list[list[str]] = []
    real_run = subprocess.run

    def _spy_run(cmd, *args, **kwargs):
        if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "git":
            git_calls.append(list(cmd))
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(pv.subprocess, "run", _spy_run)

    rec = _git_source_record(
        commit_sha=commit_sha,
        blob_sha=hashes["huge.txt"],
        git_repo="synth-repo",
        git_path="huge.txt",
        supports=["src-doc-1@L1"],
    )
    r_huge = pv.validate_record(rec, git_repos={"synth-repo": repo_dir})
    assert r_huge["ok"] is False
    assert r_huge["sources_verified"] is False
    assert any("exceeds maximum" in e for e in r_huge["errors"]), r_huge["errors"]
    assert any("cat-file" in c and "-s" in c for c in git_calls), git_calls
    assert not any("cat-file" in c and "-p" in c for c in git_calls), (
        f"cat-file -p must not be invoked on oversized blob: {git_calls}"
    )

    # Oversized local snapshot file (>16 MiB sparse file) rejected before read
    snap_dir = tmp_path / "snaps"
    snap_dir.mkdir()
    big_snap = snap_dir / "big.txt"
    with big_snap.open("wb") as fh:
        fh.truncate(17 * 1024 * 1024)
    rec_snap = _base_v02_record("0" * 64, with_counter=False, brief_ref=None, sources_root=None)
    rec_snap["sources"][0]["uri"] = "big.txt"
    r_snap = pv.validate_record(rec_snap, sources_root=snap_dir)
    assert r_snap["ok"] is False
    assert any("exceeds maximum" in e for e in r_snap["errors"])

    # Oversized brief_ref file (>16 MiB sparse file) rejected before read
    big_brief = snap_dir / "big-brief.md"
    with big_brief.open("wb") as fh:
        fh.truncate(17 * 1024 * 1024)
    _, ok_sha = _write_file(snap_dir, "notes/doc1.md", "1\n2\n3\n4\n")
    rec_brief = _base_v02_record(ok_sha, with_counter=False, brief_ref="big-brief.md", sources_root=None)
    r_brief = pv.validate_record(rec_brief, sources_root=snap_dir, brief_root=snap_dir)
    assert r_brief["ok"] is False
    assert any("root.brief_ref" in e and "exceeds maximum" in e for e in r_brief["errors"])


def test_r2_p3_1_git_version_must_be_commit_not_tree_or_tag(tmp_path: Path):
    """P3-1: git version SHA must resolve to a 'commit' object; tree, tag, and blob SHAs fail closed."""
    repo_dir = tmp_path / "repo"
    commit_sha, hashes = _init_synth_git_repo(repo_dir, {"src/app.py": b"1\n2\n3\n4\n"})
    env = {
        "PATH": os.environ["PATH"],
        "GIT_AUTHOR_NAME": "Synthetic Author",
        "GIT_AUTHOR_EMAIL": "synth@example.invalid",
        "GIT_COMMITTER_NAME": "Synthetic Committer",
        "GIT_COMMITTER_EMAIL": "synth@example.invalid",
    }
    tree_sha = subprocess.run(
        ["git", "-C", str(repo_dir), "rev-parse", "HEAD^{tree}"],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    ).stdout.strip()
    subprocess.run(
        ["git", "-C", str(repo_dir), "tag", "-a", "v1", "-m", "synthetic tag"],
        check=True,
        env=env,
    )
    tag_sha = subprocess.run(
        ["git", "-C", str(repo_dir), "rev-parse", "v1"],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    ).stdout.strip()
    blob_oid = subprocess.run(
        ["git", "-C", str(repo_dir), "rev-parse", f"{commit_sha}:src/app.py"],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    ).stdout.strip()

    for label, non_commit_sha in (("tree", tree_sha), ("tag", tag_sha), ("blob", blob_oid)):
        rec = _git_source_record(
            commit_sha=non_commit_sha,
            blob_sha=hashes["src/app.py"],
            git_repo="synth-repo",
            git_path="src/app.py",
        )
        r = pv.validate_record(rec, git_repos={"synth-repo": repo_dir})
        assert r["ok"] is False, label
        assert any("git version is not a commit" in e for e in r["errors"]), (label, r["errors"])

    rec_missing = _git_source_record(
        commit_sha="f" * 40,
        blob_sha=hashes["src/app.py"],
        git_repo="synth-repo",
        git_path="src/app.py",
    )
    r_miss = pv.validate_record(rec_missing, git_repos={"synth-repo": repo_dir})
    assert r_miss["ok"] is False
    assert any("git object not found" in e for e in r_miss["errors"])


def test_r2_p3_2_git_refs_replace_ignored(tmp_path: Path):
    """P3-2: GIT_NO_REPLACE_OBJECTS=1 ignores refs/replace substitutions."""
    repo_dir = tmp_path / "repo"
    orig_bytes = b"original1\noriginal2\noriginal3\noriginal4\n"
    forged_bytes = b"forged1\nforged2\nforged3\nforged4\n"
    commit_sha, hashes = _init_synth_git_repo(repo_dir, {"src/app.py": orig_bytes})
    orig_oid = subprocess.run(
        ["git", "-C", str(repo_dir), "rev-parse", f"{commit_sha}:src/app.py"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    forged_oid = subprocess.run(
        ["git", "-C", str(repo_dir), "hash-object", "-w", "--stdin"],
        input=forged_bytes,
        capture_output=True,
        check=True,
    ).stdout.decode("utf-8").strip()
    subprocess.run(
        ["git", "-C", str(repo_dir), "replace", orig_oid, forged_oid],
        check=True,
    )

    forged_sha = hashlib.sha256(forged_bytes).hexdigest()
    rec_forged = _git_source_record(
        commit_sha=commit_sha,
        blob_sha=forged_sha,
        git_repo="synth-repo",
        git_path="src/app.py",
    )
    r_forged = pv.validate_record(rec_forged, git_repos={"synth-repo": repo_dir})
    assert r_forged["ok"] is False
    assert any("sha256 mismatch" in e for e in r_forged["errors"])

    rec_orig = _git_source_record(
        commit_sha=commit_sha,
        blob_sha=hashes["src/app.py"],
        git_repo="synth-repo",
        git_path="src/app.py",
    )
    r_orig = pv.validate_record(rec_orig, git_repos={"synth-repo": repo_dir})
    assert r_orig["ok"] is True, r_orig["errors"]
    assert r_orig["sources_verified"] is True


def test_r2_p3_3_origin_id_embedded_64hex_and_git_repo_consistency(tmp_path: Path):
    """P3-3: Reject embedded 64-hex digests in origin_id and require uniform origin_id per git_repo."""
    _, sha1 = _write_file(tmp_path / "sources", "notes/doc1.md", "1\n2\n3\n4\n")
    for bypass_oid in (
        f"file-sha256:{sha1}",
        f"sha256-{sha1}",
        f"sha256: {sha1}",
        f"repo:demo/{sha1}/file",
        f"sha256-{sha1.upper()}",
        f"file-sha256:{sha1[:32]}\u200b{sha1[32:]}",
    ):
        rec = _base_v02_record(sha1, with_counter=False, brief_ref=None, origin_id=bypass_oid)
        r = pv.validate_record(rec, record_dir=tmp_path)
        assert r["ok"] is False, bypass_oid
        assert any("sources[0].origin_id" in e for e in r["errors"]), (bypass_oid, r["errors"])

    # Same git_repo with two different origin_ids must fail closed
    repo_dir = tmp_path / "repo"
    commit_sha, hashes = _init_synth_git_repo(
        repo_dir,
        {"src/a.py": b"a1\na2\na3\na4\n", "src/b.py": b"b1\nb2\nb3\nb4\n"},
    )
    rec_conflict = _git_source_record(
        commit_sha=commit_sha,
        blob_sha=hashes["src/a.py"],
        git_repo="synth-repo",
        git_path="src/a.py",
        origin_id="repo:synth-repo-one",
    )
    rec_conflict["sources"].append(
        {
            "id": "src-doc-2",
            "uri": f"https://example.invalid/synth-repo/blob/{commit_sha}/src/b.py",
            "origin_id": "repo:synth-repo-two",
            "version": commit_sha,
            "sha256": hashes["src/b.py"],
            "assessment": "Second file in same repo with conflicting origin_id.",
            "git_repo": "synth-repo",
            "git_path": "src/b.py",
        }
    )
    rec_conflict["claims"][0]["supports"] = ["src-doc-1@L1", "src-doc-2@L1"]
    r_conf = pv.validate_record(rec_conflict, git_repos={"synth-repo": repo_dir})
    assert r_conf["ok"] is False
    assert any("conflicting origin_id" in e and "git_repo" in e for e in r_conf["errors"])

    # Uniform origin_id across both files in synth-repo passes and collapses to 1 origin
    rec_conflict["sources"][1]["origin_id"] = "repo:synth-repo-one"
    r_ok = pv.validate_record(rec_conflict, git_repos={"synth-repo": repo_dir})
    assert r_ok["ok"] is True, r_ok["errors"]
    assert r_ok["accounting"]["distinct_evidence_origins"] == 1


def test_r2_p3_4_atomic_claim_abbreviations_entities_and_quote_boundaries(tmp_path: Path):
    """P3-4: Refined abbreviation, HTML entity, conditional no., and quote/paren sentence boundaries."""
    _, sha = _write_file(tmp_path / "sources", "notes/doc1.md", "1\n2\n3\n4\n")

    clean_cases = [
        "Smith et al. (2025) compared U.S. and U.K. latency at 9 a.m. and 3 p.m. UTC.",
        "From Jan. 2026 through Dec. 2026, Acme Corp., Beta Inc., and Gamma Ltd. passed Sec. 4 Art. 2 checks.",
        "Compare Fig. 1 vs. Fig. 2 and Eq. 3 (i.e. baseline) reviewed by Dr. A, Mr. B, Mrs. C, Ms. D, and Prof. E.",
        "Latency stays &lt;10ms &amp; throughput stays &gt;1000 rps &#8804; 5% variance &#x2014; verified.",
        "Issue no. 42 reproduces only on cold cache.",
        "Supports JSON, YAML, etc. without extra flags.",
        "In Feb., Mar., Apr., Jun., Jul., Aug., Sep., Sept., Oct., and Nov. builds stayed green.",
    ]
    for stmt in clean_cases:
        rec = _base_v02_record(sha, with_counter=False, brief_ref=None, sources_root=None)
        rec["claims"][0]["statement"] = stmt
        r = pv.validate_record(rec, sources_root=tmp_path / "sources")
        assert r["ok"] is True, r["errors"]
        assert r["warnings"] == [], (stmt, r["warnings"])

    warn_cases = [
        ('The log outputs "ok." Next it flushes WAL.', "multiple sentences"),
        ("First claim (see appendix.) Second claim.", "multiple sentences"),
        ("Supports JSON, YAML, etc. It fails on XML.", "multiple sentences"),
        ("The answer is no. Reloading is required.", "multiple sentences"),
        ("Reads &amp; writes pass; snapshots fail.", "semicolon-chained"),
    ]
    for stmt, expected in warn_cases:
        rec = _base_v02_record(sha, with_counter=False, brief_ref=None, sources_root=None)
        rec["claims"][0]["statement"] = stmt
        r = pv.validate_record(rec, sources_root=tmp_path / "sources")
        assert r["ok"] is True, r["errors"]
        assert any(expected in w for w in r["warnings"]), (stmt, r["warnings"])


def test_r2_p3_5_previous_disappearing_claim_and_next_check_warnings(tmp_path: Path):
    """P3-5: --previous emits deterministic warnings when claims[].id or next_checks[].id disappear."""
    _, sha = _write_file(tmp_path / "sources", "notes/doc1.md", "1\n2\n3\n4\n")
    v1 = _base_v02_record(sha, with_counter=False, brief_ref=None)
    v1["claims"].append(
        {
            "id": "CLM-2",
            "statement": "Cache warmups stay below 50ms on synthetic runs.",
            "kind": "fact",
            "supports": ["src-doc-1@L1-L2"],
            "evidence_kind": "reproduced_test",
            "limits": ["Synthetic local runs only."],
        }
    )
    v1["next_checks"].append(
        {
            "id": "CHK-2",
            "description": "Measure peak RSS during synthetic replay.",
            "owner": "ops-steward",
            "cost": "~10s local run",
        }
    )

    v2 = _next_rev(v1)
    v2["claims"] = [v2["claims"][0]]  # CLM-2 (with zero counters) silently dropped
    v2["next_checks"] = [v2["next_checks"][0]]  # CHK-2 silently dropped

    r = pv.validate_record(v2, record_dir=tmp_path, previous=v1)
    assert r["ok"] is True, r["errors"]
    assert any("CLM-2" in w and "disappeared" in w for w in r["warnings"]), r["warnings"]
    assert any("CHK-2" in w and "disappeared" in w for w in r["warnings"]), r["warnings"]


def test_r2_p3_6_reject_symlink_and_gitlink_allow_executable(tmp_path: Path):
    """P3-6: git ls-tree allows 100644/100755 regular files and rejects 120000 symlinks and 160000 gitlinks."""
    env = {
        "PATH": os.environ["PATH"],
        "GIT_AUTHOR_NAME": "Synthetic Author",
        "GIT_AUTHOR_EMAIL": "synth@example.invalid",
        "GIT_COMMITTER_NAME": "Synthetic Committer",
        "GIT_COMMITTER_EMAIL": "synth@example.invalid",
        "GIT_TERMINAL_PROMPT": "0",
    }
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-q", str(repo_dir)], check=True, env=env)
    (repo_dir / "src").mkdir()
    (repo_dir / "src" / "app.py").write_bytes(b"1\n2\n3\n4\n")
    (repo_dir / "bin").mkdir()
    exe_file = repo_dir / "bin" / "run.sh"
    exe_bytes = b"#!/bin/sh\necho ok\n# l3\n# l4\n"
    exe_file.write_bytes(exe_bytes)
    exe_file.chmod(0o755)
    (repo_dir / "link.txt").symlink_to("src/app.py")
    subprocess.run(["git", "-C", str(repo_dir), "add", "-A"], check=True, env=env)
    # Add a synthetic 160000 gitlink entry in the index without needing network
    subprocess.run(
        [
            "git",
            "-C",
            str(repo_dir),
            "update-index",
            "--add",
            "--cacheinfo",
            f"160000,{'a' * 40},submod",
        ],
        check=True,
        env=env,
    )
    subprocess.run(
        ["git", "-C", str(repo_dir), "commit", "-q", "-m", "modes fixture"],
        check=True,
        env=env,
    )
    commit_sha = subprocess.run(
        ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    ).stdout.strip()

    # 100755 executable regular file passes
    rec_exe = _git_source_record(
        commit_sha=commit_sha,
        blob_sha=hashlib.sha256(exe_bytes).hexdigest(),
        git_repo="synth-repo",
        git_path="bin/run.sh",
    )
    r_exe = pv.validate_record(rec_exe, git_repos={"synth-repo": repo_dir})
    assert r_exe["ok"] is True, r_exe["errors"]

    # 120000 symlink rejected even when sha256 matches the symlink target bytes!
    symlink_target_sha = hashlib.sha256(b"src/app.py").hexdigest()
    rec_sym = _git_source_record(
        commit_sha=commit_sha,
        blob_sha=symlink_target_sha,
        git_repo="synth-repo",
        git_path="link.txt",
        supports=["src-doc-1@L1"],
    )
    r_sym = pv.validate_record(rec_sym, git_repos={"synth-repo": repo_dir})
    assert r_sym["ok"] is False
    assert any("120000" in e for e in r_sym["errors"]), r_sym["errors"]

    # 160000 gitlink/submodule rejected cleanly
    rec_sub = _git_source_record(
        commit_sha=commit_sha,
        blob_sha="0" * 64,
        git_repo="synth-repo",
        git_path="submod",
        supports=["src-doc-1@L1"],
    )
    r_sub = pv.validate_record(rec_sub, git_repos={"synth-repo": repo_dir})
    assert r_sub["ok"] is False
    assert any("160000" in e and "expected 'blob'" in e for e in r_sub["errors"]), r_sub["errors"]


def test_r2_p3_7_zero_width_cf_characters_rejected(tmp_path: Path):
    """P3-7: Unicode Cf format characters (ZWSP/BOM/WJ) do not satisfy mandatory text fields."""
    _, sha = _write_file(tmp_path / "sources", "notes/doc1.md", "1\n2\n3\n4\n")
    _write_file(tmp_path, "zwsp-brief.md", "\ufeff\u200b\u2060\n")

    cf_values = ("\u200b", "\ufeff", "\u2060", " \u200b\ufeff\u2060 ")
    for cf_val in cf_values:
        mutations = [
            ("owner", lambda r, v=cf_val: r.__setitem__("owner", v)),
            ("question", lambda r, v=cf_val: r.__setitem__("question", v)),
            ("origin_id", lambda r, v=cf_val: r["sources"][0].__setitem__("origin_id", v)),
            ("statement", lambda r, v=cf_val: r["claims"][0].__setitem__("statement", v)),
            ("limits", lambda r, v=cf_val: r["claims"][0].__setitem__("limits", [v])),
            ("counter.check", lambda r, v=cf_val: r["claims"][0]["counter"][0].__setitem__("check", v)),
            ("experiment.prediction", lambda r, v=cf_val: r["experiment"].__setitem__("prediction", v)),
            ("experiment.falsifier", lambda r, v=cf_val: r["experiment"].__setitem__("falsifier", v)),
            ("next_checks.description", lambda r, v=cf_val: r["next_checks"][0].__setitem__("description", v)),
            ("next_checks.owner", lambda r, v=cf_val: r["next_checks"][0].__setitem__("owner", v)),
            ("next_checks.cost", lambda r, v=cf_val: r["next_checks"][0].__setitem__("cost", v)),
        ]
        for label, fn in mutations:
            rec = _base_v02_record(sha, with_counter=True, brief_ref=None)
            fn(rec)
            r = pv.validate_record(rec, record_dir=tmp_path)
            assert r["ok"] is False, (label, repr(cf_val))

    rec_brief = _base_v02_record(sha, with_counter=False, brief_ref="zwsp-brief.md")
    r_brief = pv.validate_record(rec_brief, record_dir=tmp_path, brief_root=tmp_path)
    assert r_brief["ok"] is False
    assert any("brief file is empty" in e for e in r_brief["errors"])


def test_r3_n1_origin_id_contiguous_64hex_and_cf_dedup(tmp_path: Path):
    """N1: Reject contiguous 64-hex origin_id bypasses (sha256<64hex>, file<64hex>) and normalize Cf chars in origin dedup."""
    _, sha1 = _write_file(tmp_path / "sources", "notes/doc1.md", "1\n2\n3\n4\n")
    _, sha2 = _write_file(tmp_path / "sources", "notes/doc2.md", "a\nb\nc\nd\n")

    for bypass_oid in (
        f"sha256{sha1}",
        f"file{sha1}",
        f"a{sha1}",
        f"FILE{sha1.upper()}",
        f"sha256{sha1[:32]}\u200b{sha1[32:]}",
    ):
        rec = _base_v02_record(sha1, with_counter=False, brief_ref=None, origin_id=bypass_oid)
        r = pv.validate_record(rec, record_dir=tmp_path)
        assert r["ok"] is False, f"expected contiguous 64-hex origin_id to fail: {bypass_oid!r}"
        assert any("sources[0].origin_id" in e for e in r["errors"]), (bypass_oid, r["errors"])

    # U+200B / Cf format characters inside or around origin_id must normalize to the same origin
    # so they cannot inflate distinct_evidence_origins from 1 to 2.
    rec_dedup = _base_v02_record(
        sha1,
        with_counter=False,
        brief_ref=None,
        origin_id="repo:mistakeknot/synth",
    )
    rec_dedup["sources"].append(
        {
            "id": "src-doc-2",
            "uri": "notes/doc2.md",
            "origin_id": "\u200b repo:mistakeknot/synth\u200b ",
            "version": "2026-01-01",
            "sha256": sha2,
            "assessment": "Second file from same repo with ZWSP-padded origin_id.",
        }
    )
    rec_dedup["claims"][0]["supports"] = ["src-doc-1@L1", "src-doc-2@L1"]
    r_dedup = pv.validate_record(rec_dedup, record_dir=tmp_path)
    assert r_dedup["ok"] is True, r_dedup["errors"]
    assert r_dedup["accounting"]["distinct_evidence_origins"] == 1, r_dedup["accounting"]
    assert r_dedup["accounting"]["evidence_origins"] == ["origin:repo:mistakeknot/synth"]

    # Same git_repo with ZWSP-padded equivalent origin_id normalizes cleanly to 1 origin
    repo_dir = tmp_path / "repo"
    commit_sha, hashes = _init_synth_git_repo(
        repo_dir,
        {"src/a.py": b"a1\na2\na3\na4\n", "src/b.py": b"b1\nb2\nb3\nb4\n"},
    )
    rec_git = _git_source_record(
        commit_sha=commit_sha,
        blob_sha=hashes["src/a.py"],
        git_repo="synth-repo",
        git_path="src/a.py",
        origin_id="repo:synth-repo",
    )
    rec_git["sources"].append(
        {
            "id": "src-doc-2",
            "uri": f"https://example.invalid/synth-repo/blob/{commit_sha}/src/b.py",
            "origin_id": "repo:synth-repo\u200b",
            "version": commit_sha,
            "sha256": hashes["src/b.py"],
            "assessment": "Second file in same repo with trailing ZWSP on origin_id.",
            "git_repo": "synth-repo",
            "git_path": "src/b.py",
        }
    )
    rec_git["claims"][0]["supports"] = ["src-doc-1@L1", "src-doc-2@L1"]
    r_git = pv.validate_record(rec_git, git_repos={"synth-repo": repo_dir})
    assert r_git["ok"] is True, r_git["errors"]
    assert r_git["accounting"]["distinct_evidence_origins"] == 1, r_git["accounting"]


def test_r3_n2_unreadable_git_repo_dir_returns_structured_error(tmp_path: Path):
    """N2: Unreadable repo dir (chmod 000) under --git-root or --git-repos returns clean error without traceback."""
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("chmod 000 does not restrict root")

    git_root = tmp_path / "git-root"
    repo_dir = git_root / "locked-repo"
    commit_sha, hashes = _init_synth_git_repo(repo_dir, {"src/app.py": b"1\n2\n3\n4\n"})
    rec = _git_source_record(
        commit_sha=commit_sha,
        blob_sha=hashes["src/app.py"],
        git_repo="locked-repo",
        git_path="src/app.py",
    )
    rec_path = tmp_path / "record.json"
    rec_path.write_text(json.dumps(rec), encoding="utf-8")

    os.chmod(repo_dir, 0o000)
    try:
        r_root = pv.validate_record(rec, git_root=git_root)
        assert r_root["ok"] is False
        assert r_root["sources_verified"] is False
        assert r_root["errors"], "expected structured error for unreadable --git-root repo"

        r_repos = pv.validate_record(rec, git_repos={"locked-repo": repo_dir})
        assert r_repos["ok"] is False
        assert r_repos["sources_verified"] is False
        assert r_repos["errors"], "expected structured error for unreadable --git-repos repo"

        for flag_args in (
            ["--git-root", str(git_root)],
            ["--git-repos", f"locked-repo={repo_dir}"],
        ):
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), str(rec_path), *flag_args, "--json"],
                capture_output=True,
                text=True,
                check=False,
            )
            assert proc.returncode == 1, (flag_args, proc.returncode, proc.stderr)
            assert "Traceback" not in proc.stderr, proc.stderr
            payload = json.loads(proc.stdout)
            assert payload["ok"] is False
            assert payload["sources_verified"] is False
            assert payload["errors"]
    finally:
        os.chmod(repo_dir, 0o755)


def test_r3_n3_core_worktree_cannot_bypass_ls_tree_symlink_check(tmp_path: Path):
    """N3: git ls-tree --full-tree prevents core.worktree prefix shift from bypassing 120000 symlink rejection."""
    env = {
        "PATH": os.environ["PATH"],
        "GIT_AUTHOR_NAME": "Synthetic Author",
        "GIT_AUTHOR_EMAIL": "synth@example.invalid",
        "GIT_COMMITTER_NAME": "Synthetic Committer",
        "GIT_COMMITTER_EMAIL": "synth@example.invalid",
        "GIT_TERMINAL_PROMPT": "0",
    }
    git_root = tmp_path / "git-root"
    repo_dir = git_root / "subrepo"
    repo_dir.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo_dir)], check=True, env=env)

    # Root entry is a 120000 symlink; nested subrepo/evil.txt is a 100644 regular file.
    (repo_dir / "evil.txt").symlink_to("target.txt")
    (repo_dir / "subrepo").mkdir()
    reg_bytes = b"innocent1\ninnocent2\n"
    (repo_dir / "subrepo" / "evil.txt").write_bytes(reg_bytes)
    subprocess.run(["git", "-C", str(repo_dir), "add", "-A"], check=True, env=env)
    subprocess.run(
        ["git", "-C", str(repo_dir), "commit", "-q", "-m", "worktree prefix fixture"],
        check=True,
        env=env,
    )
    commit_sha = subprocess.run(
        ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    ).stdout.strip()

    # core.worktree is resolved relative to .git (repo_dir/.git): "../.."` points to git_root
    # so `git -C repo_dir ls-tree` without --full-tree operates under prefix `subrepo/`.
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "core.worktree", "../.."],
        check=True,
        env=env,
    )

    symlink_target_sha = hashlib.sha256(b"target.txt").hexdigest()
    rec_sym = _git_source_record(
        commit_sha=commit_sha,
        blob_sha=symlink_target_sha,
        git_repo="subrepo",
        git_path="evil.txt",
        supports=["src-doc-1@L1"],
    )
    for label, kwargs in (
        ("--git-repos", {"git_repos": {"subrepo": repo_dir}}),
        ("--git-root", {"git_root": git_root}),
    ):
        r_sym = pv.validate_record(rec_sym, **kwargs)
        assert r_sym["ok"] is False, (label, "core.worktree bypassed 120000 symlink rejection")
        assert r_sym["sources_verified"] is False
        assert any("120000" in e for e in r_sym["errors"]), (label, r_sym["errors"])

    # Genuine nested regular file still verifies cleanly with --full-tree.
    rec_reg = _git_source_record(
        commit_sha=commit_sha,
        blob_sha=hashlib.sha256(reg_bytes).hexdigest(),
        git_repo="subrepo",
        git_path="subrepo/evil.txt",
        supports=["src-doc-1@L1-L2"],
    )
    r_reg = pv.validate_record(rec_reg, git_repos={"subrepo": repo_dir})
    assert r_reg["ok"] is True, r_reg["errors"]
    assert r_reg["sources_verified"] is True


def test_r4_p3_6_fifo_rejected_immediately_without_hang(tmp_path: Path):
    """P3-6: FIFOs passed as record, --previous, source snapshot, or brief_ref reject immediately (<1s)."""
    if not hasattr(os, "mkfifo"):
        pytest.skip("os.mkfifo not available on this platform")

    import time

    fifo_rec = tmp_path / "rec.fifo"
    os.mkfifo(fifo_rec)

    t0 = time.monotonic()
    proc_rec = subprocess.run(
        [sys.executable, str(SCRIPT), str(fifo_rec), "--json"],
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    elapsed_rec = time.monotonic() - t0
    assert elapsed_rec < 1.0, f"FIFO input took too long ({elapsed_rec:.2f}s)"
    assert proc_rec.returncode == 2
    assert "Traceback" not in proc_rec.stderr
    assert json.loads(proc_rec.stdout)["ok"] is False

    # Valid record with FIFO --previous
    _, sha = _write_file(tmp_path / "sources", "notes/doc1.md", "1\n2\n3\n4\n")
    valid_rec = _base_v02_record(sha, with_counter=False, brief_ref=None)
    valid_path = tmp_path / "valid.json"
    valid_path.write_text(json.dumps(valid_rec), encoding="utf-8")

    fifo_prev = tmp_path / "prev.fifo"
    os.mkfifo(fifo_prev)
    t1 = time.monotonic()
    proc_prev = subprocess.run(
        [sys.executable, str(SCRIPT), str(valid_path), "--previous", str(fifo_prev), "--json"],
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    elapsed_prev = time.monotonic() - t1
    assert elapsed_prev < 1.0, f"FIFO --previous took too long ({elapsed_prev:.2f}s)"
    assert proc_prev.returncode == 2
    assert "Traceback" not in proc_prev.stderr
    assert json.loads(proc_prev.stdout)["ok"] is False

    # FIFO as pinned source snapshot and FIFO as brief_ref
    fifo_src = tmp_path / "sources" / "notes" / "pipe.md"
    os.mkfifo(fifo_src)
    rec_src_fifo = _base_v02_record(sha, with_counter=False, brief_ref=None)
    rec_src_fifo["sources"][0]["uri"] = "notes/pipe.md"
    t2 = time.monotonic()
    r_src = pv.validate_record(rec_src_fifo, record_dir=tmp_path)
    assert time.monotonic() - t2 < 1.0
    assert r_src["ok"] is False
    assert any("not a regular file" in e for e in r_src["errors"])

    fifo_brief = tmp_path / "brief.fifo"
    os.mkfifo(fifo_brief)
    rec_brief_fifo = _base_v02_record(sha, with_counter=False, brief_ref="brief.fifo")
    t3 = time.monotonic()
    r_brief = pv.validate_record(rec_brief_fifo, record_dir=tmp_path, brief_root=tmp_path)
    assert time.monotonic() - t3 < 1.0
    assert r_brief["ok"] is False
    assert any("not a regular file" in e for e in r_brief["errors"])


def test_r4_p3_12_git_file_gitdir_boundary_under_git_root(tmp_path: Path):
    """P3-12: .git file gitdir/commondir escaping --git-root is rejected, while in-root and --git-repos worktrees pass."""
    env = {
        "PATH": os.environ["PATH"],
        "GIT_AUTHOR_NAME": "Synthetic Author",
        "GIT_AUTHOR_EMAIL": "synth@example.invalid",
        "GIT_COMMITTER_NAME": "Synthetic Committer",
        "GIT_COMMITTER_EMAIL": "synth@example.invalid",
        "GIT_TERMINAL_PROMPT": "0",
    }

    outside_repo = tmp_path / "outside-repo"
    commit_sha, hashes = _init_synth_git_repo(
        outside_repo, {"src/secret.py": b"line1\nline2\nline3\n"}
    )

    git_root = tmp_path / "git-root"
    git_root.mkdir()

    # 1. Relative .git gitdir file escaping --git-root -> REJECTED
    esc_rel = git_root / "esc-rel"
    esc_rel.mkdir()
    (esc_rel / ".git").write_text("gitdir: ../../outside-repo/.git\n", encoding="utf-8")
    rec_rel = _git_source_record(
        commit_sha=commit_sha,
        blob_sha=hashes["src/secret.py"],
        git_repo="esc-rel",
        git_path="src/secret.py",
        supports=["src-doc-1@L1-L2"],
    )
    r_rel = pv.validate_record(rec_rel, git_root=git_root)
    assert r_rel["ok"] is False
    assert r_rel["sources_verified"] is False
    assert any("escapes --git-root" in e for e in r_rel["errors"]), r_rel["errors"]

    # 2. Absolute .git gitdir file escaping --git-root -> REJECTED
    esc_abs = git_root / "esc-abs"
    esc_abs.mkdir()
    (esc_abs / ".git").write_text(f"gitdir: {outside_repo / '.git'}\n", encoding="utf-8")
    rec_abs = _git_source_record(
        commit_sha=commit_sha,
        blob_sha=hashes["src/secret.py"],
        git_repo="esc-abs",
        git_path="src/secret.py",
        supports=["src-doc-1@L1-L2"],
    )
    r_abs = pv.validate_record(rec_abs, git_root=git_root)
    assert r_abs["ok"] is False
    assert r_abs["sources_verified"] is False
    assert any("escapes --git-root" in e for e in r_abs["errors"]), r_abs["errors"]

    # 3. .git file pointing to an in-root gitdir whose commondir escapes --git-root -> REJECTED
    esc_cd = git_root / "esc-cd"
    esc_cd.mkdir()
    fake_gd = git_root / "fake-gd"
    fake_gd.mkdir()
    (fake_gd / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (fake_gd / "commondir").write_text(f"{outside_repo / '.git'}\n", encoding="utf-8")
    (esc_cd / ".git").write_text("gitdir: ../fake-gd\n", encoding="utf-8")
    rec_cd = _git_source_record(
        commit_sha=commit_sha,
        blob_sha=hashes["src/secret.py"],
        git_repo="esc-cd",
        git_path="src/secret.py",
        supports=["src-doc-1@L1-L2"],
    )
    r_cd = pv.validate_record(rec_cd, git_root=git_root)
    assert r_cd["ok"] is False
    assert any("commondir" in e and "escapes --git-root" in e for e in r_cd["errors"]), r_cd["errors"]

    # 4. Real linked worktree whose parent repo is ALSO inside --git-root -> ACCEPTED
    in_root_main = git_root / "in-main"
    in_sha, in_hashes = _init_synth_git_repo(
        in_root_main, {"src/app.py": b"a1\na2\na3\n"}
    )
    in_root_wt = git_root / "in-wt"
    subprocess.run(
        ["git", "-C", str(in_root_main), "worktree", "add", "-q", "--detach", str(in_root_wt)],
        check=True,
        env=env,
    )
    assert (in_root_wt / ".git").is_file()
    rec_in_wt = _git_source_record(
        commit_sha=in_sha,
        blob_sha=in_hashes["src/app.py"],
        git_repo="in-wt",
        git_path="src/app.py",
        supports=["src-doc-1@L1-L2"],
    )
    r_in_wt = pv.validate_record(rec_in_wt, git_root=git_root)
    assert r_in_wt["ok"] is True, r_in_wt["errors"]
    assert r_in_wt["sources_verified"] is True

    # 5. Explicit --git-repos ALIAS=PATH still allows linked worktrees pointing to outside parent repo -> ACCEPTED
    ext_wt = tmp_path / "ext-wt"
    subprocess.run(
        ["git", "-C", str(outside_repo), "worktree", "add", "-q", "--detach", str(ext_wt)],
        check=True,
        env=env,
    )
    assert (ext_wt / ".git").is_file()
    rec_ext_wt = _git_source_record(
        commit_sha=commit_sha,
        blob_sha=hashes["src/secret.py"],
        git_repo="ext-wt",
        git_path="src/secret.py",
        supports=["src-doc-1@L1-L2"],
    )
    r_ext_wt = pv.validate_record(rec_ext_wt, git_repos={"ext-wt": ext_wt})
    assert r_ext_wt["ok"] is True, r_ext_wt["errors"]
    assert r_ext_wt["sources_verified"] is True


# --- Round 5 Opus P3 Closure Tests: N-A & N-B (all 5 --git-root bypass layouts) ---


def test_r5_opus_na_decision_after_adoption_warning(tmp_path: Path):
    """N-A: pollard_validate.py emits a structured decision_after_adoption warning (non-breaking) when adoption < decision."""
    _, sha = _write_file(tmp_path / "sources", "notes/doc1.md", "1\n2\n3\n4\n")

    # 1. pollard/0.2 record with adoption.observed_at < decision.decided_at -> ok=True + warning
    rec_inv = _base_v02_record(sha, with_counter=False, brief_ref=None)
    rec_inv["as_of"] = "2026-12-20T12:00:00Z"
    rec_inv["decision"] = {
        "receipt_id": "DEC-2",
        "decided_at": "2026-12-20T12:00:00Z",
        "status": "approved",
        "authority": "ops-lead",
    }
    rec_inv["adoption"] = {
        "status": "adopted",
        "receipt_id": "AD-1",
        "observed_at": "2026-12-20T11:00:00Z",
        "evidence_ref": "pr:1@abc",
    }
    r_inv = pv.validate_record(rec_inv, record_dir=tmp_path)
    assert r_inv["ok"] is True, r_inv["errors"]
    assert any("decision_after_adoption" in w for w in r_inv["warnings"]), r_inv["warnings"]

    # CLI --json also exits 0 and surfaces decision_after_adoption warning
    inv_path = tmp_path / "inv.json"
    inv_path.write_text(json.dumps(rec_inv, indent=2), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), str(inv_path), "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    cli_rep = json.loads(proc.stdout)
    assert cli_rep["ok"] is True
    assert any("decision_after_adoption" in w for w in cli_rep["warnings"])

    # 2. Historical pollard/0.1 record with adoption.observed_at < decision.decided_at -> ok=True + warning (non-breaking!)
    v01_inv = {
        "schema_version": "pollard/0.1",
        "id": "pollard-v01-inv",
        "as_of": "2026-12-20T12:00:00Z",
        "owner": "pollard-lead",
        "visibility": "public",
        "question": "Historical inversion remains warning-only?",
        "sources": [
            {
                "id": "src-doc-1",
                "uri": "notes/doc1.md",
                "version": "v1",
                "sha256": sha,
                "assessment": "Synthetic log.",
            }
        ],
        "claims": [
            {
                "id": "CLM-1",
                "statement": "Historical claim.",
                "kind": "fact",
                "supports": ["src-doc-1@L1-L2"],
                "evidence_kind": "reproduced_test",
                "confidence": "medium",
                "counter": [{"id": "OBJ-1", "summary": "Caveat."}],
                "limits": ["Historical record."],
            }
        ],
        "recommendation": {"id": "REC-1", "summary": "Keep compatible.", "claim_ids": ["CLM-1"]},
        "decision": {
            "receipt_id": "DEC-HIST",
            "decided_at": "2026-12-20T12:00:00Z",
            "status": "approved",
            "authority": "ops-lead",
        },
        "experiment": {"prediction": "Passes.", "falsifier": "Fails."},
        "adoption": {
            "status": "adopted",
            "receipt_id": "AD-HIST",
            "observed_at": "2026-12-20T10:00:00Z",
            "evidence_ref": "pr:hist",
        },
        "outcome": "UNKNOWN",
    }
    r_v01 = pv.validate_record(v01_inv, sources_root=tmp_path / "sources")
    assert r_v01["ok"] is True, r_v01["errors"]
    assert any("decision_after_adoption" in w for w in r_v01["warnings"]), r_v01["warnings"]

    # 3. Normal order (decided_at <= observed_at) emits zero decision_after_adoption warning
    for obs_ts in ("2026-12-20T12:00:00Z", "2026-12-20T12:05:00Z"):
        rec_ok = copy.deepcopy(rec_inv)
        rec_ok["as_of"] = "2026-12-20T12:10:00Z"
        rec_ok["adoption"]["observed_at"] = obs_ts
        r_ok = pv.validate_record(rec_ok, record_dir=tmp_path)
        assert r_ok["ok"] is True, r_ok["errors"]
        assert not any("decision_after_adoption" in w for w in r_ok["warnings"]), r_ok["warnings"]


def test_r5_opus_nb_deep_git_root_containment_all_5_bypass_layouts(tmp_path: Path):
    """N-B: Close all 5 Opus --git-root containment bypass layouts while preserving valid worktrees."""
    env = {
        "PATH": os.environ["PATH"],
        "GIT_AUTHOR_NAME": "Synthetic Author",
        "GIT_AUTHOR_EMAIL": "synth@example.invalid",
        "GIT_COMMITTER_NAME": "Synthetic Committer",
        "GIT_COMMITTER_EMAIL": "synth@example.invalid",
        "GIT_TERMINAL_PROMPT": "0",
    }

    outside_repo = tmp_path / "outside-repo"
    out_sha, out_hashes = _init_synth_git_repo(
        outside_repo, {"src/secret.py": b"secret1\nsecret2\nsecret3\n"}
    )

    git_root = tmp_path / "git-root"
    git_root.mkdir()

    def _rec(repo_name: str, sha: str = out_sha, blob: str = out_hashes["src/secret.py"], path: str = "src/secret.py") -> dict:
        return _git_source_record(
            commit_sha=sha,
            blob_sha=blob,
            git_repo=repo_name,
            git_path=path,
            supports=["src-doc-1@L1-L2"],
        )

    # Layout 1: Real .git directory containing an escaping commondir file (relative and absolute)
    for name, cd_val in (
        ("l1-real-git-cd-rel", "../../../outside-repo/.git\n"),
        ("l1-real-git-cd-abs", f"{outside_repo / '.git'}\n"),
    ):
        repo_l1 = git_root / name
        _init_synth_git_repo(repo_l1, {"README.md": b"decoy\n"})
        (repo_l1 / ".git" / "commondir").write_text(cd_val, encoding="utf-8")
        r1 = pv.validate_record(_rec(name), git_root=git_root)
        assert r1["ok"] is False, (name, r1)
        assert r1["sources_verified"] is False
        assert any("commondir" in e and "escapes --git-root" in e for e in r1["errors"]), (name, r1["errors"])

    # Layout 2: In-root .git symlink pointing to an in-root directory that contains an escaping commondir
    in_root_gd = git_root / "in-root-gd-with-cd"
    in_root_gd.mkdir()
    (in_root_gd / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (in_root_gd / "commondir").write_text(f"{outside_repo / '.git'}\n", encoding="utf-8")
    repo_l2 = git_root / "l2-symlink-git-dir"
    repo_l2.mkdir()
    (repo_l2 / ".git").symlink_to(in_root_gd)
    r2 = pv.validate_record(_rec("l2-symlink-git-dir"), git_root=git_root)
    assert r2["ok"] is False, r2
    assert r2["sources_verified"] is False
    assert any("commondir" in e and "escapes --git-root" in e for e in r2["errors"]), r2["errors"]

    # Layout 3: .git gitdir: file with multiple non-empty lines / embedded newline / trailing payload
    legit_gd_host = git_root / "legit-gd-host"
    legit_sha, legit_hashes = _init_synth_git_repo(legit_gd_host, {"src/app.py": b"ok1\nok2\nok3\n"})
    for idx, bad_gitfile in enumerate(
        (
            "gitdir: ../legit-gd-host/.git\nextra-line\n",
            "gitdir: ../legit-gd-host/.git\r\nsecond-payload\n",
            "gitdir: ../legit-gd-host/.git\n\n",
            "gitdir: ../legit-gd-host/.git\u2028/../../../outside-repo/.git\n",
        ),
        1,
    ):
        repo_l3 = git_root / f"l3-multiline-{idx}"
        repo_l3.mkdir()
        (repo_l3 / ".git").write_text(bad_gitfile, encoding="utf-8")
        r3 = pv.validate_record(
            _rec(f"l3-multiline-{idx}", sha=legit_sha, blob=legit_hashes["src/app.py"], path="src/app.py"),
            git_root=git_root,
        )
        assert r3["ok"] is False, (idx, bad_gitfile, r3)
        assert r3["sources_verified"] is False
        assert any("exactly one line" in e for e in r3["errors"]), (idx, r3["errors"])

    # Layout 4a: Symlinked .git/objects resolving outside --git-root
    repo_l4a = git_root / "l4a-sym-objects"
    _init_synth_git_repo(repo_l4a, {"README.md": b"decoy\n"})
    import shutil

    shutil.rmtree(repo_l4a / ".git" / "objects")
    (repo_l4a / ".git" / "objects").symlink_to(outside_repo / ".git" / "objects")
    r4a = pv.validate_record(_rec("l4a-sym-objects"), git_root=git_root)
    assert r4a["ok"] is False, r4a
    assert r4a["sources_verified"] is False
    assert any("objects" in e and "escapes --git-root" in e for e in r4a["errors"]), r4a["errors"]

    # Layout 4b: Linked in-root worktree whose commondir/objects is a symlink resolving outside --git-root
    cd_sym_main = git_root / "l4b-cd-main"
    _init_synth_git_repo(cd_sym_main, {"README.md": b"decoy\n"})
    cd_sym_wt = git_root / "l4b-cd-wt"
    subprocess.run(
        ["git", "-C", str(cd_sym_main), "worktree", "add", "-q", "--detach", str(cd_sym_wt)],
        check=True,
        env=env,
    )
    shutil.rmtree(cd_sym_main / ".git" / "objects")
    (cd_sym_main / ".git" / "objects").symlink_to(outside_repo / ".git" / "objects")
    r4b = pv.validate_record(_rec("l4b-cd-wt"), git_root=git_root)
    assert r4b["ok"] is False, r4b
    assert r4b["sources_verified"] is False
    assert any("objects" in e and "escapes --git-root" in e for e in r4b["errors"]), r4b["errors"]

    # Layout 5a: objects/info/alternates in real .git dir listing an outside path (relative & absolute)
    for name, alt_text in (
        ("l5a-alt-rel", "../../../../outside-repo/.git/objects\n"),
        ("l5a-alt-abs", f"# comment\n\n{outside_repo / '.git' / 'objects'}\n"),
        ("l5a-alt-quoted", f'"{outside_repo / ".git" / "objects"}"\n'),
    ):
        repo_l5a = git_root / name
        _init_synth_git_repo(repo_l5a, {"README.md": b"decoy\n"})
        alt_dir = repo_l5a / ".git" / "objects" / "info"
        alt_dir.mkdir(parents=True, exist_ok=True)
        (alt_dir / "alternates").write_text(alt_text, encoding="utf-8")
        r5a = pv.validate_record(_rec(name), git_root=git_root)
        assert r5a["ok"] is False, (name, r5a)
        assert r5a["sources_verified"] is False
        assert any("alternates" in e for e in r5a["errors"]), (name, r5a["errors"])

    # Layout 5b: objects/info/alternates in commondir of a linked in-root worktree listing an outside path
    cd_alt_main = git_root / "l5b-cd-main"
    _init_synth_git_repo(cd_alt_main, {"README.md": b"decoy\n"})
    cd_alt_wt = git_root / "l5b-cd-wt"
    subprocess.run(
        ["git", "-C", str(cd_alt_main), "worktree", "add", "-q", "--detach", str(cd_alt_wt)],
        check=True,
        env=env,
    )
    cd_alt_info = cd_alt_main / ".git" / "objects" / "info"
    cd_alt_info.mkdir(parents=True, exist_ok=True)
    (cd_alt_info / "alternates").write_text(f"{outside_repo / '.git' / 'objects'}\n", encoding="utf-8")
    r5b = pv.validate_record(_rec("l5b-cd-wt"), git_root=git_root)
    assert r5b["ok"] is False, r5b
    assert r5b["sources_verified"] is False
    assert any("alternates" in e and "escapes --git-root" in e for e in r5b["errors"]), r5b["errors"]

    # Layout 5c: Chained alternate inside --git-root whose own info/alternates escapes --git-root
    chain_hop = git_root / "l5c-hop"
    _init_synth_git_repo(chain_hop, {"README.md": b"hop\n"})
    (chain_hop / ".git" / "objects" / "info").mkdir(parents=True, exist_ok=True)
    (chain_hop / ".git" / "objects" / "info" / "alternates").write_text(
        f"{outside_repo / '.git' / 'objects'}\n", encoding="utf-8"
    )
    chain_entry = git_root / "l5c-entry"
    _init_synth_git_repo(chain_entry, {"README.md": b"entry\n"})
    (chain_entry / ".git" / "objects" / "info").mkdir(parents=True, exist_ok=True)
    (chain_entry / ".git" / "objects" / "info" / "alternates").write_text(
        f"{chain_hop / '.git' / 'objects'}\n", encoding="utf-8"
    )
    r5c = pv.validate_record(_rec("l5c-entry"), git_root=git_root)
    assert r5c["ok"] is False, r5c
    assert any("alternates" in e and "escapes --git-root" in e for e in r5c["errors"]), r5c["errors"]

    # Positive checks: legitimate in-root worktree, legitimate in-root alternates, and explicit --git-repos worktree
    ok_wt = git_root / "ok-in-root-wt"
    subprocess.run(
        ["git", "-C", str(legit_gd_host), "worktree", "add", "-q", "--detach", str(ok_wt)],
        check=True,
        env=env,
    )
    r_ok_wt = pv.validate_record(
        _rec("ok-in-root-wt", sha=legit_sha, blob=legit_hashes["src/app.py"], path="src/app.py"),
        git_root=git_root,
    )
    assert r_ok_wt["ok"] is True, r_ok_wt["errors"]
    assert r_ok_wt["sources_verified"] is True

    ok_alt_repo = git_root / "ok-in-root-alt"
    _init_synth_git_repo(ok_alt_repo, {"README.md": b"shared\n"})
    (ok_alt_repo / ".git" / "objects" / "info").mkdir(parents=True, exist_ok=True)
    (ok_alt_repo / ".git" / "objects" / "info" / "alternates").write_text(
        f"# legitimate in-root shared object store\n\n{legit_gd_host / '.git' / 'objects'}\n",
        encoding="utf-8",
    )
    r_ok_alt = pv.validate_record(
        _rec("ok-in-root-alt", sha=legit_sha, blob=legit_hashes["src/app.py"], path="src/app.py"),
        git_root=git_root,
    )
    assert r_ok_alt["ok"] is True, r_ok_alt["errors"]
    assert r_ok_alt["sources_verified"] is True

    ext_wt = tmp_path / "ok-ext-wt"
    subprocess.run(
        ["git", "-C", str(outside_repo), "worktree", "add", "-q", "--detach", str(ext_wt)],
        check=True,
        env=env,
    )
    r_ok_ext = pv.validate_record(_rec("ok-ext-wt"), git_repos={"ok-ext-wt": ext_wt})
    assert r_ok_ext["ok"] is True, r_ok_ext["errors"]
    assert r_ok_ext["sources_verified"] is True


def test_experiment_check_by_valid_invalid_and_v01_rejected(tmp_path: Path):
    """experiment.check_by is optional strict YYYY-MM-DD in pollard/0.2 only and rejected in pollard/0.1."""
    _, sha = _write_file(tmp_path / "sources", "notes/doc1.md", "1\n2\n3\n4\n")

    # Records without check_by (or with null) remain valid in pollard/0.2
    rec_omitted = _base_v02_record(sha, brief_ref=None, sources_root=None)
    assert "check_by" not in rec_omitted["experiment"]
    assert pv.validate_record(rec_omitted)["ok"] is True

    rec_null = _base_v02_record(sha, brief_ref=None, sources_root=None)
    rec_null["experiment"]["check_by"] = None
    assert pv.validate_record(rec_null)["ok"] is True

    # Valid calendar dates pass (including leap day)
    for valid_date in ("2026-12-26", "2024-02-29", "2027-01-01"):
        rec_ok = _base_v02_record(sha, brief_ref=None, sources_root=None)
        rec_ok["experiment"]["check_by"] = valid_date
        r = pv.validate_record(rec_ok)
        assert r["ok"] is True, (valid_date, r["errors"])

    # Invalid dates and malformed formats fail closed
    for bad_date in (
        "2026-02-29",
        "2026-04-31",
        "2026-13-01",
        "2026-00-10",
        "2026-1-5",
        "2026-12-26T00:00:00Z",
        "2026-12-26\n",
        " 2026-12-26 ",
        "",
        "not-a-date",
        20261226,
        "\u0662\u0660\u0662\u0666-\u0661\u0662-\u0662\u0666",
    ):
        rec_bad = _base_v02_record(sha, brief_ref=None, sources_root=None)
        rec_bad["experiment"]["check_by"] = bad_date
        r_bad = pv.validate_record(rec_bad)
        assert r_bad["ok"] is False, (bad_date, r_bad)
        assert any("experiment.check_by" in e for e in r_bad["errors"]), (bad_date, r_bad["errors"])

    # pollard/0.1 rejects experiment.check_by as an unknown field
    rec_v01 = {
        "schema_version": "pollard/0.1",
        "id": "pollard-v01-checkby",
        "as_of": "2026-12-19T08:00:00Z",
        "owner": "pollard-lead",
        "visibility": "public",
        "question": "Does pollard/0.1 reject check_by?",
        "sources": [
            {
                "id": "src-doc-1",
                "uri": "notes/doc1.md",
                "version": "v1",
                "sha256": sha,
                "assessment": "Synthetic note.",
            }
        ],
        "claims": [
            {
                "id": "CLM-1",
                "statement": "Synthetic claim.",
                "kind": "fact",
                "supports": ["src-doc-1@L1"],
                "evidence_kind": "reproduced_test",
                "confidence": "medium",
                "counter": [{"id": "OBJ-1", "summary": "Counter."}],
                "limits": ["Synthetic only."],
            }
        ],
        "recommendation": {"id": "REC-1", "summary": "Test.", "claim_ids": ["CLM-1"]},
        "decision": None,
        "experiment": {
            "prediction": "Predict.",
            "falsifier": "Falsify.",
            "check_by": "2027-01-15",
        },
        "adoption": "UNKNOWN",
        "outcome": "UNKNOWN",
    }
    r_v01 = pv.validate_record(rec_v01)
    assert r_v01["ok"] is False
    assert any("experiment.check_by" in e and "unknown field" in e for e in r_v01["errors"]), r_v01["errors"]

    # Contract docs mention check_by and weekly due
    spec_text = SPEC.read_text(encoding="utf-8")
    assert "check_by" in spec_text
    assert "due" in spec_text and "weekly" in spec_text.lower()

