"""Offline unit, mutation, registration, contract, and hygiene tests for pollard_record.py,
the brief-first Pollard workflow (skills/pollard-brief + commands/pollard.md), and the
Skaffen -> Alephspect -> Pollard read-only feedback specification.
"""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
RECORD_CLI = ROOT / "scripts" / "pollard_record.py"
VALIDATOR_CLI = ROOT / "scripts" / "pollard_validate.py"
SKILL_MD = ROOT / "skills" / "pollard-brief" / "SKILL.md"
COMMAND_MD = ROOT / "commands" / "pollard.md"
FEEDBACK_SPEC = ROOT / "docs" / "spec" / "contracts" / "pollard-skaffen-feedback-0.1.md"
SPEC_README = ROOT / "docs" / "spec" / "README.md"
PLUGIN_JSON = ROOT / ".claude-plugin" / "plugin.json"
KIMI_JSON = ROOT / "kimi.plugin.json"

# Fragment-assembled patterns so this test file never matches its own rules.
_PRIVATE_HOSTS = "|".join(["zk" + "lw", "clavain" + r"\.local", "getbb" + r"\.app"])
HYGIENE_PATTERNS = {
    "home path": re.compile(r"/(?:ho" + "me|Us" + r"ers)/[A-Za-z0-9._-]+/"),
    "private host": re.compile(rf"\b(?:{_PRIVATE_HOSTS})\b", re.IGNORECASE),
    "aws key": re.compile(r"AKIA[A-Z0-9]{16}"),
    "slack token": re.compile(r"xox[abprs]-[A-Za-z0-9-]{10,}"),
    "stripe key": re.compile(r"sk_(?:live|test)_[A-Za-z0-9_-]{16,}"),
    "google key": re.compile(r"AIza[A-Za-z0-9_-]{35}"),
    "private key pem": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
}


def _load_record_module():
    spec = importlib.util.spec_from_file_location("pollard_record_mod", RECORD_CLI)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run_cli(*args: str, timeout: float = 30) -> tuple[int, dict, str]:
    proc = subprocess.run(
        [sys.executable, str(RECORD_CLI), *args, "--json"],
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )
    payload = json.loads(proc.stdout)
    return proc.returncode, payload, proc.stderr


def _write_source_doc(base_dir: Path, rel: str = "evidence.md", text: str = "line 1\nline 2\nline 3\nline 4\nline 5\nline 6\n") -> tuple[Path, str]:
    src_dir = base_dir / "sources"
    src_dir.mkdir(parents=True, exist_ok=True)
    doc = src_dir / rel
    doc.parent.mkdir(parents=True, exist_ok=True)
    raw = text.encode("utf-8")
    doc.write_bytes(raw)
    return src_dir, hashlib.sha256(raw).hexdigest()


def _init_synth_repo(repo_dir: Path, files: dict[str, bytes]) -> tuple[str, dict[str, str]]:
    repo_dir.mkdir(parents=True, exist_ok=True)
    env = {
        "PATH": os.environ["PATH"],
        "GIT_AUTHOR_NAME": "Synthetic Author",
        "GIT_AUTHOR_EMAIL": "synth@example.invalid",
        "GIT_COMMITTER_NAME": "Synthetic Committer",
        "GIT_COMMITTER_EMAIL": "synth@example.invalid",
        "GIT_TERMINAL_PROMPT": "0",
    }
    subprocess.run(["git", "init", "-q", str(repo_dir)], check=True, env=env)
    hashes: dict[str, str] = {}
    for rel, raw in files.items():
        p = repo_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(raw)
        hashes[rel] = hashlib.sha256(raw).hexdigest()
    subprocess.run(["git", "-C", str(repo_dir), "add", "-A"], check=True, env=env)
    subprocess.run(
        ["git", "-C", str(repo_dir), "commit", "-q", "-m", "synthetic fixture"],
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


def _make_v01_baseline(tmp_path: Path, *, empty_limits: bool = False) -> Path:
    src_dir = tmp_path / "sources"
    src_dir.mkdir(parents=True, exist_ok=True)
    doc = src_dir / "note.md"
    raw = b"line 1\nline 2\nline 3\nline 4\n"
    doc.write_bytes(raw)
    sha = hashlib.sha256(raw).hexdigest()

    rec = {
        "schema_version": "pollard/0.1",
        "id": "POLL-V01-1",
        "as_of": "2026-12-01T00:00:00Z",
        "owner": "research-lead",
        "visibility": "internal",
        "question": "Should component A adopt strategy B?",
        "sources": [
            {
                "id": "src-1",
                "uri": "note.md",
                "origin_id": "repo:synth/component-a",
                "version": "1",
                "sha256": sha,
                "assessment": "Synthetic primary note.",
            }
        ],
        "claims": [
            {
                "id": "CLM-1",
                "statement": "Strategy B cuts setup work on synthetic fixtures.",
                "kind": "fact",
                "supports": ["src-1@L1-L2"],
                "evidence_kind": "reproduced_test",
                "confidence": "medium",
                "counter": [
                    {
                        "id": "OBJ-1",
                        "summary": "Live latency may differ from synthetic harness.",
                        "status": "open",
                        "author": "reviewer-alpha",
                        "model_family": "claude",
                    }
                ],
                "limits": [] if empty_limits else ["Synthetic harness only."],
            }
        ],
        "recommendation": {
            "id": "REC-1",
            "summary": "Pilot strategy B behind a flag.",
            "claim_ids": ["CLM-1"],
        },
        "decision": None,
        "experiment": {
            "prediction": "Setup time drops without regressions.",
            "falsifier": "Revert if p95 latency rises > 10%.",
        },
        "adoption": "UNKNOWN",
        "outcome": "UNKNOWN",
    }
    rec_path = tmp_path / "v01.json"
    rec_path.write_text(json.dumps(rec, indent=2) + "\n", encoding="utf-8")
    return rec_path


# ---------------------------------------------------------------------------
# pollard_record.py init tests
# ---------------------------------------------------------------------------


def test_init_scaffolds_compact_valid_brief_and_record(tmp_path: Path):
    case_dir = tmp_path / "case-1"
    src_dir, _ = _write_source_doc(case_dir, "evidence.md")

    rc, payload, stderr = _run_cli(
        "init",
        "--out-dir",
        str(case_dir),
        "--id",
        "POLL-CASE-1",
        "--owner",
        "architecture-lead",
        "--question",
        "Should worker startup defer config parsing?",
        "--insight-ref",
        "BEAD-42",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "evidence.md#L2-L4",
    )
    assert rc == 0, (payload, stderr)
    assert payload["ok"] is True
    assert payload["schema_version"] == "pollard/0.2"
    assert "warning" not in payload
    val = payload["validation"]
    assert val["ok"] is True
    assert val["sources_verified"] is True
    assert val["accounting"]["brief_verified"] is True
    assert val["warnings"] == []

    brief_path = case_dir / "brief.md"
    record_path = case_dir / "record.json"
    assert brief_path.is_file()
    assert record_path.is_file()

    rec_lines = record_path.read_text(encoding="utf-8").splitlines()
    assert 40 <= len(rec_lines) <= 85, f"expected compact ~40-80 line JSON, got {len(rec_lines)}"

    rec = json.loads(record_path.read_text(encoding="utf-8"))
    assert rec["schema_version"] == "pollard/0.2"
    assert rec["insight_ref"] == "BEAD-42"
    assert rec["decision"] is None
    assert rec["adoption"] == "UNKNOWN"
    assert rec["outcome"] == "UNKNOWN"
    assert rec["brief_ref"] == "brief.md"
    assert rec["claims"][0]["supports"] == ["src-file-1@L2-L4"]
    assert rec["claims"][0]["evidence_kind"] == "direct_observation"
    assert rec["as_of"].endswith("Z")
    assert "BEAD-42" in brief_path.read_text(encoding="utf-8")

    # Refusing overwrite without --force
    rc_dup, payload_dup, _ = _run_cli(
        "init",
        "--out-dir",
        str(case_dir),
        "--id",
        "POLL-CASE-1",
        "--owner",
        "architecture-lead",
        "--question",
        "Duplicate?",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "evidence.md#L1-L2",
    )
    assert rc_dup == 1
    assert payload_dup["ok"] is False
    assert "already exists" in payload_dup["error"]


def test_init_pins_git_root_and_local_source_files_offline(tmp_path: Path):
    git_root = tmp_path / "repos"
    repo_dir = git_root / "synth-svc"
    commit_sha, hashes = _init_synth_repo(
        repo_dir, {"src/worker.py": b"def run():\n    return True\n# end\n"}
    )

    case_dir = tmp_path / "case-git"
    src_dir = case_dir / "sources"
    src_dir.mkdir(parents=True)
    local_bytes = b"note 1\nnote 2\nnote 3\n"
    (src_dir / "host-check.txt").write_bytes(local_bytes)
    local_sha = hashlib.sha256(local_bytes).hexdigest()

    rc, payload, _ = _run_cli(
        "init",
        "--out-dir",
        str(case_dir),
        "--id",
        "POLL-GIT-1",
        "--owner",
        "platform-steward",
        "--visibility",
        "public",
        "--question",
        "Does worker.py exit cleanly?",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "host-check.txt#L1-L2",
        "--git-root",
        str(git_root),
        "--git-source",
        "synth-svc:src/worker.py#L1-L2",
    )
    assert rc == 0, payload
    assert payload["validation"]["sources_verified"] is True
    assert payload["validation"]["accounting"]["git_verified_source_count"] == 1
    assert payload["validation"]["accounting"]["distinct_evidence_origins"] == 2
    assert "warning" not in payload

    rec = json.loads((case_dir / "record.json").read_text(encoding="utf-8"))
    assert rec["sources_root"] == "sources"
    assert rec["claims"][0]["evidence_kind"] == "direct_observation"
    assert rec["claims"][0]["supports"] == ["src-file-1@L1-L2", "src-git-1@L1-L2"]
    git_src = next(s for s in rec["sources"] if s.get("git_repo") == "synth-svc")
    assert git_src["version"] == commit_sha
    assert git_src["sha256"] == hashes["src/worker.py"]
    assert git_src["origin_id"] == "repo:synth-svc"
    file_src = next(s for s in rec["sources"] if s["id"] == "src-file-1")
    assert file_src["sha256"] == local_sha

    # Standalone validator confirms 0 errors and verified sources
    v_proc = subprocess.run(
        [
            sys.executable,
            str(VALIDATOR_CLI),
            str(case_dir / "record.json"),
            "--brief-root",
            str(case_dir),
            "--git-root",
            str(git_root),
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert v_proc.returncode == 0, v_proc.stdout + v_proc.stderr
    v_rep = json.loads(v_proc.stdout)
    assert v_rep["ok"] is True
    assert v_rep["sources_verified"] is True
    assert v_rep["accounting"]["brief_verified"] is True

    # Also verify explicit --git-repos NAME=PATH with explicit @COMMIT#L... via --source-git alias
    case_explicit = tmp_path / "case-git-explicit"
    rc_e, payload_e, _ = _run_cli(
        "init",
        "--out-dir",
        str(case_explicit),
        "--id",
        "POLL-GIT-2",
        "--owner",
        "platform-steward",
        "--question",
        "Does explicit @COMMIT#L pin verify?",
        "--git-repos",
        f"synth-svc={repo_dir}",
        "--source-git",
        f"synth-svc:src/worker.py@{commit_sha}#L2-L3",
    )
    assert rc_e == 0, payload_e
    assert payload_e["validation"]["sources_verified"] is True
    assert payload_e["validation"]["accounting"]["git_verified_source_count"] == 1
    rec_e = json.loads((case_explicit / "record.json").read_text(encoding="utf-8"))
    assert rec_e["claims"][0]["supports"] == ["src-git-1@L2-L3"]
    assert rec_e["claims"][0]["evidence_kind"] == "direct_observation"


def test_p2_2_and_p3_3_explicit_line_ranges_no_fabricated_provenance_no_brief_self_citation(tmp_path: Path):
    """P2-2 + P3-3: Require external source, never self-cite brief.md, validate #L ranges, never fabricate @L1-L5."""
    # P3-3: init without --source-file or --git-source fails closed
    no_src_dir = tmp_path / "no-src"
    rc_ns, p_ns, _ = _run_cli(
        "init",
        "--out-dir",
        str(no_src_dir),
        "--id",
        "POLL-NOSRC",
        "--owner",
        "ops-lead",
        "--question",
        "Must fail without sources?",
    )
    assert rc_ns == 1
    assert p_ns["ok"] is False
    assert p_ns["errors"]
    assert "brief.md" in p_ns["error"]
    assert not no_src_dir.exists()

    # Prepare external local source + git repo
    ext_src_dir, _ = _write_source_doc(
        tmp_path / "ext",
        "spec.md",
        "L1\nL2\nL3\nL4\nL5\nL6\nL7\n",
    )
    git_root = tmp_path / "repos"
    commit_sha, _ = _init_synth_repo(
        git_root / "svc",
        {"mod.py": b"a=1\nb=2\nc=3\nd=4\n"},
    )

    # P2-2: omitting #L... must NOT fabricate @L1-L5 or direct_observation; uses @L1 + unverified + warning
    unranged_dir = tmp_path / "unranged"
    rc_u, p_u, err_u = _run_cli(
        "init",
        "--out-dir",
        str(unranged_dir),
        "--id",
        "POLL-UNRANGED",
        "--owner",
        "ops-lead",
        "--question",
        "Unranged source?",
        "--sources-root",
        str(ext_src_dir),
        "--source-file",
        "spec.md",
    )
    assert rc_u == 0, (p_u, err_u)
    assert p_u["ok"] is True
    assert p_u["validation"]["ok"] is True
    assert "warning" in p_u and "#Lstart-Lend" in p_u["warning"]
    assert p_u["warnings"]
    assert "WARN:" in err_u
    rec_u = json.loads((unranged_dir / "record.json").read_text(encoding="utf-8"))
    assert rec_u["claims"][0]["supports"] == ["src-file-1@L1"]
    assert rec_u["claims"][0]["evidence_kind"] == "unverified"

    # P2-2: explicitly passing --evidence-kind direct_observation WITHOUT #L... fails closed
    rc_bad_ek, p_bad_ek, _ = _run_cli(
        "init",
        "--out-dir",
        str(tmp_path / "bad-ek"),
        "--id",
        "POLL-BADEK",
        "--owner",
        "ops-lead",
        "--question",
        "Refuse direct_observation without line range?",
        "--sources-root",
        str(ext_src_dir),
        "--source-file",
        "spec.md",
        "--evidence-kind",
        "direct_observation",
    )
    assert rc_bad_ek == 1
    assert p_bad_ek["ok"] is False
    assert "explicit #L" in p_bad_ek["error"]

    # P2-2: out-of-bounds, reversed, zero, and malformed #L ranges fail closed
    for bad_spec in (
        "spec.md#L1-L99",
        "spec.md#L5-L2",
        "spec.md#L0",
        "spec.md#L0-L2",
        "spec.md#notlines",
    ):
        rc_b, p_b, _ = _run_cli(
            "init",
            "--out-dir",
            str(tmp_path / "bad-range"),
            "--id",
            "POLL-BADRANGE",
            "--owner",
            "ops-lead",
            "--question",
            "Bad range?",
            "--sources-root",
            str(ext_src_dir),
            "--source-file",
            bad_spec,
        )
        assert rc_b == 1, (bad_spec, p_b)
        assert p_b["ok"] is False

    # Out-of-bounds line range on --source-git fails closed
    rc_gb, p_gb, _ = _run_cli(
        "init",
        "--out-dir",
        str(tmp_path / "bad-git-range"),
        "--id",
        "POLL-GBAD",
        "--owner",
        "ops-lead",
        "--question",
        "Git out of bounds?",
        "--git-root",
        str(git_root),
        "--source-git",
        f"svc:mod.py@{commit_sha}#L1-L10",
    )
    assert rc_gb == 1
    assert p_gb["ok"] is False
    assert "out of bounds" in p_gb["error"]

    # Single-line #L3 on --source-file and --source-git
    single_dir = tmp_path / "single-line"
    rc_s, p_s, _ = _run_cli(
        "init",
        "--out-dir",
        str(single_dir),
        "--id",
        "POLL-SINGLE",
        "--owner",
        "ops-lead",
        "--question",
        "Single line pins?",
        "--sources-root",
        str(ext_src_dir),
        "--source-file",
        "spec.md#L3",
        "--git-root",
        str(git_root),
        "--source-git",
        "svc:mod.py#L4",
    )
    assert rc_s == 0, p_s
    rec_s = json.loads((single_dir / "record.json").read_text(encoding="utf-8"))
    assert rec_s["claims"][0]["supports"] == ["src-file-1@L3", "src-git-1@L4"]
    assert rec_s["claims"][0]["evidence_kind"] == "direct_observation"

    # P3-3: editing brief.md after init MUST NEVER break pollard_validate.py or subsequent record-*
    brief_path = single_dir / "brief.md"
    brief_path.write_text(
        brief_path.read_text(encoding="utf-8") + "\n## Follow-up Notes\nEdited freely after init.\n",
        encoding="utf-8",
    )
    v_proc = subprocess.run(
        [
            sys.executable,
            str(VALIDATOR_CLI),
            str(single_dir / "record.json"),
            "--sources-root",
            str(ext_src_dir),
            "--brief-root",
            str(single_dir),
            "--git-root",
            str(git_root),
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert v_proc.returncode == 0, v_proc.stdout + v_proc.stderr
    v_rep = json.loads(v_proc.stdout)
    assert v_rep["ok"] is True
    assert v_rep["sources_verified"] is True
    assert v_rep["accounting"]["brief_verified"] is True

    rc_dec, p_dec, _ = _run_cli(
        "record-decision",
        str(single_dir / "record.json"),
        "--out",
        str(single_dir / "record.v2.json"),
        "--receipt-id",
        "DEC-BRIEF-EDIT",
        "--status",
        "approved",
        "--authority",
        "ops-lead",
        "--sources-root",
        str(ext_src_dir),
        "--brief-root",
        str(single_dir),
        "--git-root",
        str(git_root),
        "--require-verified-sources",
    )
    assert rc_dec == 0, p_dec

    # P3-3: explicitly attempting to self-cite existing brief.md via --source-file fails closed
    self_dir = tmp_path / "self-cite"
    self_dir.mkdir()
    (self_dir / "brief.md").write_text("# existing brief\nline 2\n", encoding="utf-8")
    rc_sc, p_sc, _ = _run_cli(
        "init",
        "--out-dir",
        str(self_dir),
        "--force",
        "--id",
        "POLL-SELF",
        "--owner",
        "ops-lead",
        "--question",
        "Refuse self-citing brief.md?",
        "--sources-root",
        str(self_dir),
        "--source-file",
        "brief.md#L1",
    )
    assert rc_sc == 1
    assert p_sc["ok"] is False
    assert "self-cite" in p_sc["error"]


def test_init_fail_closed_leaves_no_partial_files_or_tmp_artifacts(tmp_path: Path):
    src_dir, _ = _write_source_doc(tmp_path / "shared-src", "doc.md")

    # Invalid email owner fails closed and leaves directory completely absent (P3-8)
    bad_dir = tmp_path / "bad-owner" / "nested"
    rc, payload, _ = _run_cli(
        "init",
        "--out-dir",
        str(bad_dir),
        "--id",
        "POLL-BAD-1",
        "--owner",
        "person@example.invalid",
        "--question",
        "Should this fail?",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "doc.md#L1-L2",
    )
    assert rc == 1
    assert payload["ok"] is False
    assert not (tmp_path / "bad-owner").exists()

    # Path traversal in --source-file fails closed
    trav_dir = tmp_path / "trav"
    rc_t, payload_t, _ = _run_cli(
        "init",
        "--out-dir",
        str(trav_dir),
        "--id",
        "POLL-TRAV-1",
        "--owner",
        "ops-lead",
        "--question",
        "Traverse?",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "../escape.txt#L1",
    )
    assert rc_t == 1
    assert payload_t["ok"] is False
    assert not trav_dir.exists()

    # Symlink blob in --git-source rejected fail-closed
    git_root = tmp_path / "sym-repos"
    sym_repo = git_root / "sym-svc"
    sym_repo.mkdir(parents=True)
    env = {
        "PATH": os.environ["PATH"],
        "GIT_AUTHOR_NAME": "Synthetic Author",
        "GIT_AUTHOR_EMAIL": "synth@example.invalid",
        "GIT_COMMITTER_NAME": "Synthetic Committer",
        "GIT_COMMITTER_EMAIL": "synth@example.invalid",
        "GIT_TERMINAL_PROMPT": "0",
    }
    subprocess.run(["git", "init", "-q", str(sym_repo)], check=True, env=env)
    (sym_repo / "target.txt").write_bytes(b"ok\n")
    (sym_repo / "link.txt").symlink_to("target.txt")
    subprocess.run(["git", "-C", str(sym_repo), "add", "-A"], check=True, env=env)
    subprocess.run(["git", "-C", str(sym_repo), "commit", "-q", "-m", "sym"], check=True, env=env)

    sym_out = tmp_path / "sym-out"
    rc_s, payload_s, _ = _run_cli(
        "init",
        "--out-dir",
        str(sym_out),
        "--id",
        "POLL-SYM-1",
        "--owner",
        "ops-lead",
        "--question",
        "Reject symlink?",
        "--git-root",
        str(git_root),
        "--git-source",
        "sym-svc:link.txt#L1",
    )
    assert rc_s == 1
    assert payload_s["ok"] is False
    assert "120000" in payload_s["error"]
    assert not sym_out.exists()


# ---------------------------------------------------------------------------
# Full receipt lifecycle & continuity tests (record-decision/adoption/outcome & revise)
# ---------------------------------------------------------------------------


def test_full_v02_receipt_lifecycle_and_previous_continuity(tmp_path: Path):
    case_dir = tmp_path / "lifecycle"
    src_dir, _ = _write_source_doc(case_dir, "evidence.md")
    rc0, p0, _ = _run_cli(
        "init",
        "--out-dir",
        str(case_dir),
        "--id",
        "POLL-LIFE-1",
        "--owner",
        "architecture-lead",
        "--question",
        "Should cache warming move off startup?",
        "--as-of",
        "2026-12-19T10:00:00Z",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "evidence.md#L1-L3",
    )
    assert rc0 == 0, p0
    r1_path = case_dir / "record.json"
    orig_stmt = json.loads(r1_path.read_text(encoding="utf-8"))["claims"][0]["statement"]

    # 1. record-decision (adoption & outcome MUST remain "UNKNOWN")
    r2_path = case_dir / "record.v2.json"
    rc1, p1, _ = _run_cli(
        "record-decision",
        str(r1_path),
        "--out",
        str(r2_path),
        "--receipt-id",
        "CITADEL-DEC-101",
        "--status",
        "approved",
        "--authority",
        "engineering-lead",
        "--insight-ref",
        "INSIGHT-900",
        "--brief-root",
        str(case_dir),
    )
    assert rc1 == 0, p1
    r2 = json.loads(r2_path.read_text(encoding="utf-8"))
    assert r2["decision"]["receipt_id"] == "CITADEL-DEC-101"
    assert r2["insight_ref"] == "INSIGHT-900"
    assert r2["adoption"] == "UNKNOWN"
    assert r2["outcome"] == "UNKNOWN"
    assert r2["claims"][0]["statement"] == orig_stmt
    assert r2["as_of"] > "2026-12-19T10:00:00Z"

    # 2. record-adoption (outcome MUST remain "UNKNOWN")
    r3_path = case_dir / "record.v3.json"
    rc2, p2, _ = _run_cli(
        "record-adoption",
        str(r2_path),
        "--out",
        str(r3_path),
        "--status",
        "adopted",
        "--receipt-id",
        "PR-77-MERGED",
        "--evidence-ref",
        "pr:77@1234567890ab",
        "--brief-root",
        str(case_dir),
    )
    assert rc2 == 0, p2
    r3 = json.loads(r3_path.read_text(encoding="utf-8"))
    assert r3["adoption"]["status"] == "adopted"
    assert r3["adoption"]["receipt_id"] == "PR-77-MERGED"
    assert r3["outcome"] == "UNKNOWN"
    assert r3["as_of"] > r2["as_of"]

    # 3. record-outcome (in-place atomic swap on record.v3.json)
    rc3, p3, _ = _run_cli(
        "record-outcome",
        str(r3_path),
        "--in-place",
        "--status",
        "helped",
        "--receipt-id",
        "ALSP-2026W51-01",
        "--evidence-ref",
        "alephspect:ALSP-2026W51-01",
        "--brief-root",
        str(case_dir),
        "--require-verified-sources",
    )
    assert rc3 == 0, p3
    r4 = json.loads(r3_path.read_text(encoding="utf-8"))
    assert r4["outcome"]["status"] == "helped"
    assert r4["outcome"]["evidence_ref"] == "alephspect:ALSP-2026W51-01"
    assert r4["claims"][0]["statement"] == orig_stmt
    assert r4["as_of"] > r3["as_of"]
    assert not [p for p in case_dir.iterdir() if p.name.endswith(".tmp")]


def test_revise_supports_v01_append_only_status_changes_and_upgrade(tmp_path: Path):
    v01_path = _make_v01_baseline(tmp_path)
    v01_rev2 = tmp_path / "v01.r2.json"

    # 1. Transition OBJ-1 open -> deferred on pollard/0.1 while keeping schema_version 0.1
    rc1, p1, _ = _run_cli(
        "revise",
        str(v01_path),
        "--out",
        str(v01_rev2),
        "--as-of",
        "2026-12-02T00:00:00Z",
        "--decision-receipt-id",
        "DEC-1",
        "--decision-status",
        "approved",
        "--decision-authority",
        "platform-lead",
        "--status-change",
        "OBJ-1:open:deferred:Waiting for staging latency benchmark",
        "--sources-root",
        str(tmp_path / "sources"),
    )
    assert rc1 == 0, p1
    d2 = json.loads(v01_rev2.read_text(encoding="utf-8"))
    assert d2["schema_version"] == "pollard/0.1"
    assert d2["claims"][0]["counter"][0]["status"] == "deferred"
    assert len(d2["status_changes"]) == 1
    assert d2["status_changes"][0]["to_status"] == "deferred"

    # 2. Append deferred -> addressed, remove terminally settled OBJ-1, and upgrade to pollard/0.2
    v02_path = tmp_path / "v02.r3.json"
    rc2, p2, _ = _run_cli(
        "revise",
        str(v01_rev2),
        "--out",
        str(v02_path),
        "--as-of",
        "2026-12-03T00:00:00Z",
        "--upgrade-to-0-2",
        "--status-change",
        "OBJ-1:deferred:addressed:Verified latency on staging benchmark",
        "--remove-settled",
        "OBJ-1",
        "--sources-root",
        str(tmp_path / "sources"),
    )
    assert rc2 == 0, p2
    d3 = json.loads(v02_path.read_text(encoding="utf-8"))
    assert d3["schema_version"] == "pollard/0.2"
    assert "confidence" not in d3["claims"][0]
    assert d3["claims"][0]["counter"] == []
    assert len(d3["status_changes"]) == 2
    assert d3["status_changes"][0] == d2["status_changes"][0]
    assert d3["status_changes"][1]["from_status"] == "deferred"
    assert d3["status_changes"][1]["to_status"] == "addressed"

    # Upgrading a v0.1 record with empty limits[] MUST fail closed (v0.2 requires non-empty limits[])
    bad_v01 = _make_v01_baseline(tmp_path / "empty-lim", empty_limits=True)
    bad_out = tmp_path / "empty-lim" / "upgraded.json"
    rc_bad, p_bad, _ = _run_cli(
        "revise",
        str(bad_v01),
        "--out",
        str(bad_out),
        "--upgrade-to-0-2",
        "--status-change",
        "OBJ-1:open:addressed:Settled",
        "--remove-settled",
        "OBJ-1",
        "--sources-root",
        str(tmp_path / "empty-lim" / "sources"),
    )
    assert rc_bad == 1
    assert p_bad["ok"] is False
    assert not bad_out.exists()


# ---------------------------------------------------------------------------
# R2 Hardening Tests: P2-1, P3-1, P3-2, P3-4, P3-5, P3-6, P3-7, P3-8, P3-9, P3-11, P3-12
# ---------------------------------------------------------------------------


def test_p2_1_revise_and_record_refuse_overwrite_and_nonregular_targets(tmp_path: Path):
    """P2-1: Refuse overwriting existing --out without --force; reject FIFO/symlink/dir even with --force."""
    case_dir = tmp_path / "p2-1"
    src_dir, _ = _write_source_doc(case_dir, "doc.md")
    rc0, p0, _ = _run_cli(
        "init",
        "--out-dir",
        str(case_dir),
        "--id",
        "POLL-P21",
        "--owner",
        "ops-lead",
        "--question",
        "Overwrite protection?",
        "--as-of",
        "2026-12-19T10:00:00Z",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "doc.md#L1-L2",
    )
    assert rc0 == 0, p0
    r1 = case_dir / "record.json"
    r2 = case_dir / "record.v2.json"
    rc_d, _, _ = _run_cli(
        "record-decision",
        str(r1),
        "--out",
        str(r2),
        "--receipt-id",
        "DEC-1",
        "--status",
        "approved",
        "--authority",
        "ops-lead",
        "--as-of",
        "2026-12-19T11:00:00Z",
    )
    assert rc_d == 0

    existing = case_dir / "existing.txt"
    existing.write_text("sentinel-keep-me\n", encoding="utf-8")

    # Fails without --force on record-adoption
    rc_nf, p_nf, _ = _run_cli(
        "record-adoption",
        str(r2),
        "--out",
        str(existing),
        "--status",
        "adopted",
        "--receipt-id",
        "PR-1",
        "--evidence-ref",
        "pr:1@abc",
        "--as-of",
        "2026-12-19T12:00:00Z",
    )
    assert rc_nf == 1
    assert p_nf["ok"] is False
    assert "already exists" in p_nf["error"]
    assert existing.read_text(encoding="utf-8") == "sentinel-keep-me\n"

    # Also fails without --force on revise
    rc_rev_nf, p_rev_nf, _ = _run_cli(
        "revise",
        str(r2),
        "--out",
        str(existing),
        "--insight-ref",
        "BEAD-99",
    )
    assert rc_rev_nf == 1
    assert p_rev_nf["ok"] is False
    assert existing.read_text(encoding="utf-8") == "sentinel-keep-me\n"

    # Rejects FIFO even WITH --force (immediately, no hang)
    if hasattr(os, "mkfifo"):
        fifo_out = case_dir / "out.fifo"
        os.mkfifo(fifo_out)
        t0 = time.monotonic()
        rc_fifo, p_fifo, _ = _run_cli(
            "record-adoption",
            str(r2),
            "--out",
            str(fifo_out),
            "--force",
            "--status",
            "adopted",
            "--receipt-id",
            "PR-1",
            "--evidence-ref",
            "pr:1@abc",
            "--as-of",
            "2026-12-19T12:00:00Z",
            timeout=5,
        )
        assert time.monotonic() - t0 < 1.0
        assert rc_fifo == 1
        assert p_fifo["ok"] is False
        assert "non-regular" in p_fifo["error"]

    # Rejects symlink and directory even WITH --force
    sym_out = case_dir / "sym.json"
    sym_out.symlink_to(existing)
    rc_sym, p_sym, _ = _run_cli(
        "record-adoption",
        str(r2),
        "--out",
        str(sym_out),
        "--force",
        "--status",
        "adopted",
        "--receipt-id",
        "PR-1",
        "--evidence-ref",
        "pr:1@abc",
    )
    assert rc_sym == 1 and p_sym["ok"] is False and "symlink" in p_sym["error"]
    assert existing.read_text(encoding="utf-8") == "sentinel-keep-me\n"

    dir_out = case_dir / "a-dir"
    dir_out.mkdir()
    rc_dir, p_dir, _ = _run_cli(
        "record-adoption",
        str(r2),
        "--out",
        str(dir_out),
        "--force",
        "--status",
        "adopted",
        "--receipt-id",
        "PR-1",
        "--evidence-ref",
        "pr:1@abc",
    )
    assert rc_dir == 1 and p_dir["ok"] is False and "directory" in p_dir["error"]

    # Succeeds on regular existing file ONLY with --force
    rc_ok, p_ok, _ = _run_cli(
        "record-adoption",
        str(r2),
        "--out",
        str(existing),
        "--force",
        "--status",
        "adopted",
        "--receipt-id",
        "PR-1",
        "--evidence-ref",
        "pr:1@abc",
        "--as-of",
        "2026-12-19T12:00:00Z",
    )
    assert rc_ok == 0, p_ok
    assert json.loads(existing.read_text(encoding="utf-8"))["adoption"]["receipt_id"] == "PR-1"


def test_p3_1_prevent_silent_receipt_overwrite_requires_supersede(tmp_path: Path):
    """P3-1: Refuse overwriting existing decision/adoption/outcome without --supersede; allow with --supersede."""
    case_dir = tmp_path / "p3-1"
    src_dir, _ = _write_source_doc(case_dir, "doc.md")
    rc0, _, _ = _run_cli(
        "init",
        "--out-dir",
        str(case_dir),
        "--id",
        "POLL-P31",
        "--owner",
        "ops-lead",
        "--question",
        "Receipt supersession?",
        "--as-of",
        "2026-12-19T10:00:00Z",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "doc.md#L1-L2",
    )
    assert rc0 == 0
    r1 = case_dir / "record.json"
    r2 = case_dir / "r2.json"
    r3 = case_dir / "r3.json"
    r4 = case_dir / "r4.json"

    assert _run_cli(
        "record-decision", str(r1), "--out", str(r2),
        "--receipt-id", "DEC-1", "--status", "approved", "--authority", "lead",
        "--as-of", "2026-12-19T11:00:00Z",
    )[0] == 0

    # Overwriting decision without --supersede fails
    rc_d_fail, p_d_fail, _ = _run_cli(
        "record-decision", str(r2), "--out", str(case_dir / "r2-dup.json"),
        "--receipt-id", "DEC-2", "--status", "deferred", "--authority", "lead",
        "--as-of", "2026-12-19T11:30:00Z",
    )
    assert rc_d_fail == 1 and "--supersede" in p_d_fail["error"]

    # Overwriting decision WITH --supersede succeeds
    rc_d_sup, p_d_sup, err_d_sup = _run_cli(
        "record-decision", str(r2), "--out", str(case_dir / "r2-sup.json"),
        "--supersede", "--receipt-id", "DEC-2", "--status", "approved", "--authority", "lead",
        "--as-of", "2026-12-19T11:30:00Z",
    )
    assert rc_d_sup == 0, p_d_sup
    assert p_d_sup["superseded_receipts"][0]["field"] == "decision"
    assert "NOTE: superseded decision receipt" in err_d_sup

    # Adoption adopted -> rejected fails without --supersede, succeeds with --supersede
    assert _run_cli(
        "record-adoption", str(r2), "--out", str(r3),
        "--status", "adopted", "--receipt-id", "AD-1", "--evidence-ref", "pr:1",
        "--as-of", "2026-12-19T12:00:00Z",
    )[0] == 0

    rc_a_fail, p_a_fail, _ = _run_cli(
        "record-adoption", str(r3), "--out", str(case_dir / "r3-rej.json"),
        "--status", "rejected", "--receipt-id", "AD-2", "--evidence-ref", "pr:1-revert",
        "--as-of", "2026-12-19T12:30:00Z",
    )
    assert rc_a_fail == 1 and "--supersede" in p_a_fail["error"]

    rc_a_sup, p_a_sup, err_a_sup = _run_cli(
        "record-adoption", str(r3), "--out", str(case_dir / "r3-rej.json"),
        "--supersede", "--status", "rejected", "--receipt-id", "AD-2", "--evidence-ref", "pr:1-revert",
        "--as-of", "2026-12-19T12:30:00Z",
    )
    assert rc_a_sup == 0, p_a_sup
    assert p_a_sup["superseded_receipts"][0]["field"] == "adoption"
    assert "NOTE: superseded adoption receipt" in err_a_sup
    assert json.loads((case_dir / "r3-rej.json").read_text(encoding="utf-8"))["adoption"]["status"] == "rejected"

    # Outcome helped -> regressed fails without --supersede, succeeds with --supersede
    assert _run_cli(
        "record-outcome", str(r3), "--out", str(r4),
        "--status", "helped", "--receipt-id", "OUT-1", "--evidence-ref", "alephspect:S-1",
        "--as-of", "2026-12-19T13:00:00Z",
    )[0] == 0

    rc_o_fail, p_o_fail, _ = _run_cli(
        "record-outcome", str(r4), "--out", str(case_dir / "r4-reg.json"),
        "--status", "regressed", "--receipt-id", "OUT-2", "--evidence-ref", "alephspect:S-2",
        "--as-of", "2026-12-19T14:00:00Z",
    )
    assert rc_o_fail == 1 and "--supersede" in p_o_fail["error"]

    rc_o_sup, p_o_sup, err_o_sup = _run_cli(
        "record-outcome", str(r4), "--out", str(case_dir / "r4-reg.json"),
        "--supersede", "--status", "regressed", "--receipt-id", "OUT-2", "--evidence-ref", "alephspect:S-2",
        "--as-of", "2026-12-19T14:00:00Z",
    )
    assert rc_o_sup == 0, p_o_sup
    assert p_o_sup["superseded_receipts"][0]["field"] == "outcome"
    assert "NOTE: superseded outcome receipt" in err_o_sup
    assert json.loads((case_dir / "r4-reg.json").read_text(encoding="utf-8"))["outcome"]["status"] == "regressed"


def test_p3_2_decision_adoption_temporal_consistency(tmp_path: Path):
    """P3-2: Reject adoption when decision is null unless --allow-without-decision; reject observed_at < decided_at."""
    case_dir = tmp_path / "p3-2"
    src_dir, _ = _write_source_doc(case_dir, "doc.md")
    assert _run_cli(
        "init", "--out-dir", str(case_dir), "--id", "POLL-P32",
        "--owner", "ops-lead", "--question", "Temporal consistency?",
        "--as-of", "2026-12-19T10:00:00Z",
        "--sources-root", str(src_dir), "--source-file", "doc.md#L1-L2",
    )[0] == 0
    r1 = case_dir / "record.json"

    # 1. decision is null -> record-adoption fails without --allow-without-decision
    rc_nod, p_nod, _ = _run_cli(
        "record-adoption", str(r1), "--out", str(case_dir / "ad-fail.json"),
        "--status", "adopted", "--receipt-id", "AD-1", "--evidence-ref", "pr:1",
        "--as-of", "2026-12-19T11:00:00Z",
    )
    assert rc_nod == 1
    assert "--allow-without-decision" in p_nod["error"]
    assert not (case_dir / "ad-fail.json").exists()

    # 2. decision is null -> succeeds WITH --allow-without-decision
    rc_hist, p_hist, _ = _run_cli(
        "record-adoption", str(r1), "--out", str(case_dir / "ad-hist.json"),
        "--allow-without-decision", "--status", "adopted", "--receipt-id", "AD-HIST",
        "--evidence-ref", "pr:hist", "--as-of", "2026-12-19T11:00:00Z",
    )
    assert rc_hist == 0, p_hist

    # 3. Record decision at 12:00Z, then reject adoption observed_at 11:30Z (< decided_at)
    r2 = case_dir / "r2-dec.json"
    assert _run_cli(
        "record-decision", str(r1), "--out", str(r2),
        "--receipt-id", "DEC-1", "--status", "approved", "--authority", "lead",
        "--as-of", "2026-12-19T12:00:00Z", "--decided-at", "2026-12-19T12:00:00Z",
    )[0] == 0

    rc_early, p_early, _ = _run_cli(
        "record-adoption", str(r2), "--out", str(case_dir / "ad-early.json"),
        "--status", "adopted", "--receipt-id", "AD-EARLY", "--evidence-ref", "pr:early",
        "--as-of", "2026-12-19T13:00:00Z", "--observed-at", "2026-12-19T11:30:00Z",
    )
    assert rc_early == 1
    assert "cannot predate decision.decided_at" in p_early["error"]
    assert not (case_dir / "ad-early.json").exists()

    # 4. observed_at == decided_at succeeds
    rc_eq, p_eq, _ = _run_cli(
        "record-adoption", str(r2), "--out", str(case_dir / "ad-eq.json"),
        "--status", "adopted", "--receipt-id", "AD-EQ", "--evidence-ref", "pr:eq",
        "--as-of", "2026-12-19T13:00:00Z", "--observed-at", "2026-12-19T12:00:00Z",
    )
    assert rc_eq == 0, p_eq


def test_p3_4_upgrade_to_0_2_objection_check_and_noop_guard(tmp_path: Path):
    """P3-4: Support --objection-check ID:TEXT during v0.1->v0.2 upgrade and reject --upgrade-to-0-2 on v0.2."""
    v01_path = _make_v01_baseline(tmp_path / "up")
    src_root = tmp_path / "up" / "sources"

    # Upgrading v0.1 with open OBJ-1 WITHOUT --objection-check fails closed
    rc_nocheck, p_nocheck, _ = _run_cli(
        "revise", str(v01_path), "--out", str(tmp_path / "up" / "v02-fail.json"),
        "--upgrade-to-0-2", "--sources-root", str(src_root),
    )
    assert rc_nocheck == 1 and p_nocheck["ok"] is False

    # Upgrading v0.1 WITH --objection-check keeps OBJ-1 open with mandatory check populated
    v02_open = tmp_path / "up" / "v02-open.json"
    rc_ok, p_ok, _ = _run_cli(
        "revise", str(v01_path), "--out", str(v02_open),
        "--upgrade-to-0-2",
        "--objection-check", "OBJ-1:Run staging p95 latency benchmark before full rollout",
        "--sources-root", str(src_root),
    )
    assert rc_ok == 0, p_ok
    d = json.loads(v02_open.read_text(encoding="utf-8"))
    assert d["schema_version"] == "pollard/0.2"
    assert "confidence" not in d["claims"][0]
    assert d["claims"][0]["counter"][0]["id"] == "OBJ-1"
    assert d["claims"][0]["counter"][0]["status"] == "open"
    assert d["claims"][0]["counter"][0]["check"] == "Run staging p95 latency benchmark before full rollout"

    # Reject unknown objection ID in --objection-check
    rc_unk, p_unk, _ = _run_cli(
        "revise", str(v01_path), "--out", str(tmp_path / "up" / "v02-unk.json"),
        "--upgrade-to-0-2",
        "--objection-check", "OBJ-MISSING:Check text",
        "--sources-root", str(src_root),
    )
    assert rc_unk == 1 and "unknown" in p_unk["error"]

    # No-op guard: reject --upgrade-to-0-2 on a record already at pollard/0.2
    rc_noop, p_noop, _ = _run_cli(
        "revise", str(v02_open), "--out", str(tmp_path / "up" / "v02-noop.json"),
        "--upgrade-to-0-2", "--sources-root", str(src_root),
    )
    assert rc_noop == 1
    assert p_noop["ok"] is False
    assert "already at schema_version 'pollard/0.2'" in p_noop["error"]
    assert not (tmp_path / "up" / "v02-noop.json").exists()


def test_p3_5_zero_python_tracebacks_on_os_and_unicode_errors(tmp_path: Path, capsys, monkeypatch):
    """P3-5: Catch OSError, TimeoutExpired, and UnicodeError cleanly with structured JSON and zero tracebacks."""
    src_dir, _ = _write_source_doc(tmp_path / "src", "doc.md")

    # 1. Parent path is a regular file (init)
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("file\n", encoding="utf-8")
    rc1, p1, err1 = _run_cli(
        "init",
        "--out-dir",
        str(blocker / "child"),
        "--id",
        "POLL-OS1",
        "--owner",
        "ops-lead",
        "--question",
        "Parent is file?",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "doc.md#L1",
    )
    assert rc1 == 1
    assert p1["ok"] is False and p1["errors"]
    assert "Traceback" not in err1

    # 2. Parent path is a regular file (revise)
    valid_dir = tmp_path / "valid"
    assert _run_cli(
        "init", "--out-dir", str(valid_dir), "--id", "POLL-OS2",
        "--owner", "ops-lead", "--question", "Valid?",
        "--sources-root", str(src_dir), "--source-file", "doc.md#L1",
    )[0] == 0
    rc2, p2, err2 = _run_cli(
        "record-decision",
        str(valid_dir / "record.json"),
        "--out",
        str(blocker / "out.json"),
        "--receipt-id",
        "DEC-1",
        "--status",
        "approved",
        "--authority",
        "ops-lead",
    )
    assert rc2 == 1
    assert p2["ok"] is False and p2["errors"]
    assert "Traceback" not in err2

    # 3. Lone surrogate in --question (in-process direct main() + subprocess raw non-UTF-8 byte)
    pr = _load_record_module()
    rc_sur = pr.main(
        [
            "init",
            "--out-dir",
            str(tmp_path / "sur-out"),
            "--id",
            "POLL-SUR",
            "--owner",
            "ops-lead",
            "--question",
            "Bad \ud800 surrogate?",
            "--sources-root",
            str(src_dir),
            "--source-file",
            "doc.md#L1",
            "--json",
        ]
    )
    captured = capsys.readouterr()
    assert rc_sur == 1
    assert "Traceback" not in captured.err
    p_sur = json.loads(captured.out)
    assert p_sur["ok"] is False and p_sur["errors"]
    assert "surrogate" in p_sur["error"].lower()
    assert not (tmp_path / "sur-out").exists()

    # Subprocess with raw invalid UTF-8 bytes in argv (becomes surrogateescape on Linux)
    raw_sur_proc = subprocess.run(
        [
            sys.executable,
            str(RECORD_CLI),
            "init",
            "--out-dir",
            str(tmp_path / "sur-sub"),
            "--id",
            "POLL-SUR2",
            "--owner",
            "ops-lead",
            "--question",
            os.fsdecode(b"bad\x80question"),
            "--sources-root",
            str(src_dir),
            "--source-file",
            "doc.md#L1",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert raw_sur_proc.returncode == 1
    assert "Traceback" not in raw_sur_proc.stderr
    p_raw_sur = json.loads(raw_sur_proc.stdout)
    assert p_raw_sur["ok"] is False and p_raw_sur["errors"]

    # 4. subprocess.TimeoutExpired caught cleanly with zero traceback
    def _boom_timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=["git"], timeout=1)

    monkeypatch.setattr(pr.subprocess, "run", _boom_timeout)
    rc_to = pr.main(
        [
            "record-decision",
            str(valid_dir / "record.json"),
            "--out",
            str(tmp_path / "timeout-out.json"),
            "--receipt-id",
            "DEC-TO",
            "--status",
            "approved",
            "--authority",
            "ops-lead",
            "--json",
        ]
    )
    cap_to = capsys.readouterr()
    assert rc_to == 1
    assert "Traceback" not in cap_to.err
    p_to = json.loads(cap_to.out)
    assert p_to["ok"] is False and p_to["errors"]
    assert not (tmp_path / "timeout-out.json").exists()


def test_p3_6_fifo_rejected_immediately_in_pollard_record(tmp_path: Path):
    """P3-6: pollard_record.py rejects FIFO inputs and FIFO --source-file immediately (<1s)."""
    if not hasattr(os, "mkfifo"):
        pytest.skip("os.mkfifo not available on this platform")

    fifo_in = tmp_path / "input.fifo"
    os.mkfifo(fifo_in)
    t0 = time.monotonic()
    rc_in, p_in, err_in = _run_cli(
        "record-decision",
        str(fifo_in),
        "--out",
        str(tmp_path / "never.json"),
        "--receipt-id",
        "DEC-1",
        "--status",
        "approved",
        "--authority",
        "ops-lead",
        timeout=5,
    )
    assert time.monotonic() - t0 < 1.0
    assert rc_in == 1
    assert p_in["ok"] is False and p_in["errors"]
    assert "Traceback" not in err_in
    assert not (tmp_path / "never.json").exists()

    src_dir = tmp_path / "fifo-src"
    src_dir.mkdir()
    os.mkfifo(src_dir / "pipe.md")
    t1 = time.monotonic()
    rc_sf, p_sf, err_sf = _run_cli(
        "init",
        "--out-dir",
        str(tmp_path / "fifo-init"),
        "--id",
        "POLL-FIFO",
        "--owner",
        "ops-lead",
        "--question",
        "FIFO source?",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "pipe.md#L1",
        timeout=5,
    )
    assert time.monotonic() - t1 < 1.0
    assert rc_sf == 1
    assert p_sf["ok"] is False and p_sf["errors"]
    assert "Traceback" not in err_sf
    assert not (tmp_path / "fifo-init").exists()


def test_p3_7_preserve_file_modes_and_private_visibility_permissions(tmp_path: Path):
    """P3-7: Private visibility writes 0600; --in-place preserves 0600; new files respect umask."""
    src_dir, _ = _write_source_doc(tmp_path / "src", "doc.md")

    # 1. visibility=private writes 0600 for both brief.md and record.json
    priv_dir = tmp_path / "priv"
    rc_p, p_p, _ = _run_cli(
        "init",
        "--out-dir",
        str(priv_dir),
        "--id",
        "POLL-PRIV",
        "--owner",
        "ops-lead",
        "--visibility",
        "private",
        "--question",
        "Private permissions?",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "doc.md#L1-L2",
    )
    assert rc_p == 0, p_p
    assert stat.S_IMODE((priv_dir / "record.json").stat().st_mode) == 0o600
    assert stat.S_IMODE((priv_dir / "brief.md").stat().st_mode) == 0o600

    # New --out from a visibility=private record is also 0600
    priv_v2 = priv_dir / "record.v2.json"
    rc_pv2, _, _ = _run_cli(
        "record-decision",
        str(priv_dir / "record.json"),
        "--out",
        str(priv_v2),
        "--receipt-id",
        "DEC-P",
        "--status",
        "approved",
        "--authority",
        "ops-lead",
    )
    assert rc_pv2 == 0
    assert stat.S_IMODE(priv_v2.stat().st_mode) == 0o600

    # 2. 0600 internal record MUST stay 0600 across --in-place (never widened to 0644)
    int_dir = tmp_path / "internal-600"
    assert _run_cli(
        "init",
        "--out-dir",
        str(int_dir),
        "--id",
        "POLL-INT600",
        "--owner",
        "ops-lead",
        "--visibility",
        "internal",
        "--question",
        "Keep 0600 in-place?",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "doc.md#L1-L2",
    )[0] == 0
    rec_600 = int_dir / "record.json"
    os.chmod(rec_600, 0o600)
    assert stat.S_IMODE(rec_600.stat().st_mode) == 0o600

    rc_ip, p_ip, _ = _run_cli(
        "record-decision",
        str(rec_600),
        "--in-place",
        "--receipt-id",
        "DEC-600",
        "--status",
        "approved",
        "--authority",
        "ops-lead",
    )
    assert rc_ip == 0, p_ip
    assert stat.S_IMODE(rec_600.stat().st_mode) == 0o600

    # 3. Restrictive umask 0077 is respected for new internal files (never widened to 0644)
    umask_dir = tmp_path / "umask-077"
    proc_u = subprocess.run(
        [
            sys.executable,
            str(RECORD_CLI),
            "init",
            "--out-dir",
            str(umask_dir),
            "--id",
            "POLL-UMASK",
            "--owner",
            "ops-lead",
            "--visibility",
            "internal",
            "--question",
            "Respect umask 0077?",
            "--sources-root",
            str(src_dir),
            "--source-file",
            "doc.md#L1-L2",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
        umask=0o077,
    )
    assert proc_u.returncode == 0, proc_u.stdout + proc_u.stderr
    assert stat.S_IMODE((umask_dir / "record.json").stat().st_mode) == 0o600
    assert stat.S_IMODE((umask_dir / "brief.md").stat().st_mode) == 0o600


def test_p3_8_no_orphaned_directories_on_failed_validation(tmp_path: Path):
    """P3-8: Neither failed init nor failed revise creates any new directories."""
    src_dir, _ = _write_source_doc(tmp_path / "src", "doc.md")

    # Failed init (invalid record ID) leaves nested target directory absent
    init_orphan_root = tmp_path / "orphan-init-a"
    rc_i, p_i, _ = _run_cli(
        "init",
        "--out-dir",
        str(init_orphan_root / "b" / "c"),
        "--id",
        "bad id with spaces!",
        "--owner",
        "ops-lead",
        "--question",
        "Should leave zero dirs?",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "doc.md#L1-L2",
    )
    assert rc_i == 1 and p_i["ok"] is False
    assert not init_orphan_root.exists()

    # Valid baseline then failed revise (non-advancing as_of) leaves nested --out dir absent
    base_dir = tmp_path / "base"
    assert _run_cli(
        "init",
        "--out-dir",
        str(base_dir),
        "--id",
        "POLL-ORPH",
        "--owner",
        "ops-lead",
        "--question",
        "Valid base?",
        "--as-of",
        "2026-12-19T12:00:00Z",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "doc.md#L1-L2",
    )[0] == 0

    rev_orphan_root = tmp_path / "orphan-rev-a"
    rc_r, p_r, _ = _run_cli(
        "record-decision",
        str(base_dir / "record.json"),
        "--out",
        str(rev_orphan_root / "b" / "out.json"),
        "--receipt-id",
        "DEC-OLD",
        "--status",
        "approved",
        "--authority",
        "ops-lead",
        "--as-of",
        "2026-12-19T12:00:00Z",
    )
    assert rc_r == 1 and p_r["ok"] is False
    assert not rev_orphan_root.exists()


def test_p3_9_init_rejects_identical_resolved_record_and_brief_paths(tmp_path: Path):
    """P3-9: Reject --record and --brief resolving to the same file."""
    src_dir, _ = _write_source_doc(tmp_path / "src", "doc.md")
    case_dir = tmp_path / "same-path"

    for extra_args in (
        ["--record", str(case_dir / "same.json"), "--brief", str(case_dir / "same.json")],
        ["--record", str(case_dir / "." / "record.json"), "--brief", str(case_dir / "sub" / ".." / "record.json")],
        ["--brief", str(case_dir / "record.json")],
    ):
        rc, payload, _ = _run_cli(
            "init",
            "--out-dir",
            str(case_dir),
            *extra_args,
            "--id",
            "POLL-SAME",
            "--owner",
            "ops-lead",
            "--question",
            "Same path?",
            "--sources-root",
            str(src_dir),
            "--source-file",
            "doc.md#L1",
        )
        assert rc == 1, (extra_args, payload)
        assert payload["ok"] is False
        assert "same file" in payload["error"]
    assert not case_dir.exists()


def test_p3_11_text_sanitization_and_markdown_injection_prevention(tmp_path: Path):
    """P3-11: Reject Cc/Cf/Cs/Zl/Zp chars across CLI inputs and neutralize Markdown heading injection in brief.md."""
    src_dir, _ = _write_source_doc(tmp_path / "src", "doc.md")

    # Reject newlines (markdown heading injection), bidi RLO, ZWSP, ANSI ESC, and Zl in init fields
    bad_init_cases = [
        ("--question", "Real Q?\n\n## Decision\n\nApproved"),
        ("--recommendation", "Rec\r\n## Outcome\r\nHelped"),
        ("--owner", "ops\u202elead"),
        ("--owner", "ops\u200blead"),
        ("--claim", "Atomic\x1b[31m claim."),
        ("--limit", "Limit\u2028injected"),
    ]
    for flag, bad_val in bad_init_cases:
        args = [
            "init",
            "--out-dir",
            str(tmp_path / "bad-txt"),
            "--id",
            "POLL-TXT",
            "--owner",
            "ops-lead",
            "--question",
            "Clean question?",
            "--sources-root",
            str(src_dir),
            "--source-file",
            "doc.md#L1",
        ]
        if flag in ("--owner", "--question"):
            idx = args.index(flag)
            args[idx + 1] = bad_val
        else:
            args.extend([flag, bad_val])
        rc, payload, _ = _run_cli(*args)
        assert rc == 1, (flag, bad_val, payload)
        assert payload["ok"] is False
        assert "disallowed Unicode" in payload["error"]

    # Single-line --question starting with "## Decision" is escaped in brief.md so it cannot inject a heading
    md_dir = tmp_path / "md-escape"
    rc_md, p_md, _ = _run_cli(
        "init",
        "--out-dir",
        str(md_dir),
        "--id",
        "POLL-MD",
        "--owner",
        "ops-lead",
        "--question",
        "## Decision: Approved",
        "--recommendation",
        "## Outcome: Helped",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "doc.md#L1-L2",
    )
    assert rc_md == 0, p_md
    brief_lines = (md_dir / "brief.md").read_text(encoding="utf-8").splitlines()
    assert not any(line.startswith("## Decision:") for line in brief_lines)
    assert not any(line.startswith("## Outcome:") for line in brief_lines)
    assert r"\## Decision: Approved" in brief_lines
    assert r"\## Outcome: Helped" in brief_lines

    # Reject Cc/Cf in receipt fields (record-decision / record-adoption / revise)
    rec_path = md_dir / "record.json"
    for bad_receipt_args in (
        ["record-decision", str(rec_path), "--out", str(md_dir / "bad1.json"), "--receipt-id", "DEC\x1b1", "--status", "approved", "--authority", "lead"],
        ["record-decision", str(rec_path), "--out", str(md_dir / "bad2.json"), "--receipt-id", "DEC-1", "--status", "approved\u200b", "--authority", "lead"],
        ["record-decision", str(rec_path), "--out", str(md_dir / "bad3.json"), "--receipt-id", "DEC-1", "--status", "approved", "--authority", "lead\nfake"],
        ["record-adoption", str(rec_path), "--out", str(md_dir / "bad4.json"), "--allow-without-decision", "--status", "adopted", "--receipt-id", "AD-1", "--evidence-ref", "pr:1\u202e2"],
    ):
        rc_br, p_br, _ = _run_cli(*bad_receipt_args)
        assert rc_br == 1, (bad_receipt_args, p_br)
        assert p_br["ok"] is False
        assert "disallowed Unicode" in p_br["error"]


def test_p3_12_pollard_record_init_rejects_escaping_gitdir_under_git_root(tmp_path: Path):
    """P3-12: pollard_record.py init rejects .git gitdir files escaping --git-root, allows --git-repos worktrees."""
    env = {
        "PATH": os.environ["PATH"],
        "GIT_AUTHOR_NAME": "Synthetic Author",
        "GIT_AUTHOR_EMAIL": "synth@example.invalid",
        "GIT_COMMITTER_NAME": "Synthetic Committer",
        "GIT_COMMITTER_EMAIL": "synth@example.invalid",
        "GIT_TERMINAL_PROMPT": "0",
    }
    outside_repo = tmp_path / "outside"
    _init_synth_repo(outside_repo, {"src/a.py": b"x=1\ny=2\n"})

    git_root = tmp_path / "git-root"
    escaped = git_root / "escaped"
    escaped.mkdir(parents=True)
    (escaped / ".git").write_text(f"gitdir: {outside_repo / '.git'}\n", encoding="utf-8")

    rc_esc, p_esc, _ = _run_cli(
        "init",
        "--out-dir",
        str(tmp_path / "out-esc"),
        "--id",
        "POLL-ESC",
        "--owner",
        "ops-lead",
        "--question",
        "Reject escaping gitdir?",
        "--git-root",
        str(git_root),
        "--git-source",
        "escaped:src/a.py#L1",
    )
    assert rc_esc == 1
    assert p_esc["ok"] is False
    assert "escapes --git-root" in p_esc["error"]
    assert not (tmp_path / "out-esc").exists()

    # Explicit --git-repos worktree works cleanly
    wt = tmp_path / "linked-wt"
    subprocess.run(
        ["git", "-C", str(outside_repo), "worktree", "add", "-q", "--detach", str(wt)],
        check=True,
        env=env,
    )
    rc_wt, p_wt, _ = _run_cli(
        "init",
        "--out-dir",
        str(tmp_path / "out-wt"),
        "--id",
        "POLL-WT",
        "--owner",
        "ops-lead",
        "--question",
        "Allow explicit worktree?",
        "--git-repos",
        f"wt={wt}",
        "--git-source",
        "wt:src/a.py#L1-L2",
    )
    assert rc_wt == 0, p_wt
    assert p_wt["validation"]["sources_verified"] is True


@pytest.mark.parametrize(
    "case_name",
    [
        "outcome_before_adoption",
        "helped_after_rejected_adoption",
        "non_advancing_as_of",
        "outcome_predates_adoption",
        "decided_at_postdates_as_of",
        "remove_unsettled_objection",
        "incomplete_adoption_group",
        "no_mutation_requested",
        "duplicate_json_key_baseline",
        "symlink_output_refused",
        "require_verified_sources_without_git_root",
    ],
)
def test_revise_fail_closed_mutations_leave_target_untouched(tmp_path: Path, case_name: str):
    case_dir = tmp_path / case_name
    src_dir, _ = _write_source_doc(case_dir, "doc.md")
    rc_init, p_init, _ = _run_cli(
        "init",
        "--out-dir",
        str(case_dir),
        "--id",
        "POLL-MUT-1",
        "--owner",
        "ops-lead",
        "--question",
        "Does fail-closed mutation leave disk untouched?",
        "--as-of",
        "2026-12-19T12:00:00Z",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "doc.md#L1-L2",
    )
    assert rc_init == 0, p_init
    rec_path = case_dir / "record.json"
    before_bytes = rec_path.read_bytes()

    if case_name == "outcome_before_adoption":
        rc, payload, _ = _run_cli(
            "record-outcome",
            str(rec_path),
            "--in-place",
            "--status",
            "helped",
            "--receipt-id",
            "OUT-1",
            "--evidence-ref",
            "eval:1",
        )
        assert rc == 1 and payload["ok"] is False
        assert rec_path.read_bytes() == before_bytes
    elif case_name == "helped_after_rejected_adoption":
        rej_path = case_dir / "rej.json"
        rc_a, _, _ = _run_cli(
            "record-adoption",
            str(rec_path),
            "--out",
            str(rej_path),
            "--allow-without-decision",
            "--status",
            "rejected",
            "--receipt-id",
            "AD-REJ",
            "--evidence-ref",
            "pr:closed",
            "--as-of",
            "2026-12-19T13:00:00Z",
        )
        assert rc_a == 0
        rej_before = rej_path.read_bytes()
        rc, payload, _ = _run_cli(
            "record-outcome",
            str(rej_path),
            "--in-place",
            "--status",
            "helped",
            "--receipt-id",
            "OUT-BAD",
            "--evidence-ref",
            "eval:bad",
            "--as-of",
            "2026-12-19T14:00:00Z",
        )
        assert rc == 1 and payload["ok"] is False
        assert rej_path.read_bytes() == rej_before
    elif case_name == "non_advancing_as_of":
        rc, payload, _ = _run_cli(
            "record-decision",
            str(rec_path),
            "--in-place",
            "--receipt-id",
            "DEC-OLD",
            "--status",
            "approved",
            "--authority",
            "ops-lead",
            "--as-of",
            "2026-12-19T12:00:00Z",
        )
        assert rc == 1 and payload["ok"] is False
        assert rec_path.read_bytes() == before_bytes
    elif case_name == "outcome_predates_adoption":
        ad_path = case_dir / "ad.json"
        rc_a, _, _ = _run_cli(
            "record-adoption",
            str(rec_path),
            "--out",
            str(ad_path),
            "--allow-without-decision",
            "--status",
            "adopted",
            "--receipt-id",
            "AD-1",
            "--evidence-ref",
            "pr:1",
            "--as-of",
            "2026-12-19T14:00:00Z",
            "--observed-at",
            "2026-12-19T14:00:00Z",
        )
        assert rc_a == 0
        ad_before = ad_path.read_bytes()
        rc, payload, _ = _run_cli(
            "record-outcome",
            str(ad_path),
            "--in-place",
            "--status",
            "helped",
            "--receipt-id",
            "OUT-EARLY",
            "--evidence-ref",
            "eval:early",
            "--as-of",
            "2026-12-19T15:00:00Z",
            "--observed-at",
            "2026-12-19T13:00:00Z",
        )
        assert rc == 1 and payload["ok"] is False
        assert ad_path.read_bytes() == ad_before
    elif case_name == "decided_at_postdates_as_of":
        rc, payload, _ = _run_cli(
            "record-decision",
            str(rec_path),
            "--in-place",
            "--receipt-id",
            "DEC-FUTURE",
            "--status",
            "approved",
            "--authority",
            "ops-lead",
            "--as-of",
            "2026-12-19T13:00:00Z",
            "--decided-at",
            "2026-12-19T14:00:00Z",
        )
        assert rc == 1 and payload["ok"] is False
        assert rec_path.read_bytes() == before_bytes
    elif case_name == "remove_unsettled_objection":
        v01 = _make_v01_baseline(case_dir / "v01")
        v01_before = v01.read_bytes()
        rc, payload, _ = _run_cli(
            "revise",
            str(v01),
            "--in-place",
            "--remove-settled",
            "OBJ-1",
            "--sources-root",
            str(case_dir / "v01" / "sources"),
        )
        assert rc == 1 and payload["ok"] is False
        assert v01.read_bytes() == v01_before
    elif case_name == "incomplete_adoption_group":
        rc, payload, _ = _run_cli(
            "revise",
            str(rec_path),
            "--in-place",
            "--adoption-status",
            "adopted",
        )
        assert rc == 1 and payload["ok"] is False
        assert "incomplete adoption receipt" in payload["error"]
        assert rec_path.read_bytes() == before_bytes
    elif case_name == "no_mutation_requested":
        rc, payload, _ = _run_cli("revise", str(rec_path), "--in-place")
        assert rc == 1 and payload["ok"] is False
        assert rec_path.read_bytes() == before_bytes
    elif case_name == "duplicate_json_key_baseline":
        dup_path = case_dir / "dup.json"
        dup_path.write_text('{"id": "A", "id": "B"}\n', encoding="utf-8")
        out_path = case_dir / "out.json"
        rc, payload, _ = _run_cli(
            "record-decision",
            str(dup_path),
            "--out",
            str(out_path),
            "--receipt-id",
            "D1",
            "--status",
            "approved",
            "--authority",
            "ops-lead",
        )
        assert rc == 1 and payload["ok"] is False
        assert "duplicate JSON object key" in payload["error"]
        assert not out_path.exists()
    elif case_name == "symlink_output_refused":
        real_target = case_dir / "real.json"
        real_target.write_text("untouched\n", encoding="utf-8")
        sym_out = case_dir / "sym.json"
        sym_out.symlink_to(real_target)
        rc, payload, _ = _run_cli(
            "record-decision",
            str(rec_path),
            "--out",
            str(sym_out),
            "--receipt-id",
            "D1",
            "--status",
            "approved",
            "--authority",
            "ops-lead",
        )
        assert rc == 1 and payload["ok"] is False
        assert "symlink" in payload["error"]
        assert real_target.read_text(encoding="utf-8") == "untouched\n"
    elif case_name == "require_verified_sources_without_git_root":
        git_root = case_dir / "repos"
        _init_synth_repo(git_root / "svc", {"src/a.py": b"x = 1\n"})
        g_case = case_dir / "gcase"
        rc_g, _, _ = _run_cli(
            "init",
            "--out-dir",
            str(g_case),
            "--id",
            "POLL-G1",
            "--owner",
            "ops-lead",
            "--question",
            "Git verified?",
            "--git-root",
            str(git_root),
            "--git-source",
            "svc:src/a.py#L1",
        )
        assert rc_g == 0
        g_rec = g_case / "record.json"
        g_before = g_rec.read_bytes()
        rc, payload, _ = _run_cli(
            "record-decision",
            str(g_rec),
            "--in-place",
            "--receipt-id",
            "DEC-G1",
            "--status",
            "approved",
            "--authority",
            "ops-lead",
            "--require-verified-sources",
        )
        assert rc == 1 and payload["ok"] is False
        assert "sources_verified=false" in payload["error"]
        assert g_rec.read_bytes() == g_before

    # Never leak temporary files on failed revisions
    assert not [p for p in case_dir.iterdir() if p.name.endswith(".tmp")]


# ---------------------------------------------------------------------------
# Registration, workflow contract, Skaffen feedback spec & hygiene checks
# ---------------------------------------------------------------------------


def _parse_frontmatter(path: Path) -> tuple[dict, str]:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---")
    parts = text.split("---", 2)
    assert len(parts) >= 3
    return yaml.safe_load(parts[1]), parts[2]


def test_pollard_brief_skill_and_command_registration_and_zero_collision():
    plugin = json.loads(PLUGIN_JSON.read_text(encoding="utf-8"))
    kimi = json.loads(KIMI_JSON.read_text(encoding="utf-8"))

    assert "./skills/pollard-brief" in plugin["skills"]
    assert "./commands/pollard.md" in plugin["commands"]
    assert kimi["description"] == plugin["description"]

    skill_dirs = {Path(p).name for p in plugin["skills"]}
    cmd_stems = {Path(p).stem for p in plugin["commands"]}
    assert not (skill_dirs & cmd_stems), f"skill/command collision: {skill_dirs & cmd_stems}"

    s_fm, s_body = _parse_frontmatter(SKILL_MD)
    c_fm, c_body = _parse_frontmatter(COMMAND_MD)
    assert s_fm["name"] == SKILL_MD.parent.name == "pollard-brief"
    assert c_fm["name"] == COMMAND_MD.stem == "pollard"
    assert s_fm.get("description") and c_fm.get("description")

    cli_ref_body = (ROOT / "skills" / "pollard-brief" / "references" / "cli-procedures.md").read_text(encoding="utf-8")
    assert "references/cli-procedures.md" in s_body
    s_lower = s_body.lower()
    for token in (
        "scripts/pollard_record.py",
        "scripts/pollard_validate.py",
        "/pollard:interpeer",
        "/pollard:dialectic",
        "limits",
        "falsifier",
        '"UNKNOWN"',
    ):
        assert token in s_body, f"skills/pollard-brief/SKILL.md missing {token!r}"
    for safeguard in (
        "no unapproved paid api spend",
        "within budget",
        "observation windows close",
        "before writing or updating any receipt",
    ):
        assert safeguard in s_lower, f"skills/pollard-brief/SKILL.md missing safeguard {safeguard!r}"

    # Detailed 5-workflow escalation ladder, #Lstart-Lend provenance, Graduation Bar, and receipt CLI live in cli-procedures.md
    for token in (
        "research",
        "explore",
        "review",
        "dialectic",
        "evaluate",
        "scripts/pollard_record.py init",
        "scripts/pollard_validate.py",
        "#Lstart-Lend",
        "direct_observation",
        "unverified",
        "/pollard:interpeer",
        "/pollard:dialectic",
        "Graduation Bar",
        "limits[]",
        "falsifier",
        "record-decision",
        "record-adoption",
        "record-outcome",
        '"UNKNOWN"',
    ):
        assert token in cli_ref_body, f"skills/pollard-brief/references/cli-procedures.md missing {token!r}"

    # SKILL.md itself stays concise and free of internal receipt/platform jargon
    assert len(s_body.splitlines()) <= 45, f"skills/pollard-brief/SKILL.md too long ({len(s_body.splitlines())} lines)"
    for jargon in ("5C", "Graduation Bar", "origin_id", "Alephspect", "Alephrank", "FluxBench"):
        assert jargon not in s_body, f"skills/pollard-brief/SKILL.md should keep {jargon!r} in references/cli-procedures.md"

    assert "pollard:pollard-brief" in c_body
    assert "scripts/pollard_record.py" in c_body
    assert "Graduation Bar" in c_body


def test_pollard_record_cli_is_stdlib_only_and_executable():
    mode = stat.S_IMODE(RECORD_CLI.stat().st_mode)
    assert mode & stat.S_IXUSR, f"scripts/pollard_record.py must be executable (got {oct(mode)})"
    assert mode & stat.S_IROTH, f"scripts/pollard_record.py must be world-readable (got {oct(mode)})"

    tree = ast.parse(RECORD_CLI.read_text(encoding="utf-8"))
    stdlib = set(sys.stdlib_module_names) | {"pollard_validate"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".", 1)[0]
                assert top in stdlib, f"non-stdlib import in pollard_record.py: {alias.name}"
        elif isinstance(node, ast.ImportFrom) and node.module:
            top = node.module.split(".", 1)[0]
            assert top in stdlib, f"non-stdlib import in pollard_record.py: {node.module}"


def test_skaffen_alephspect_pollard_feedback_spec_registered_and_complete():
    assert FEEDBACK_SPEC.is_file(), f"missing {FEEDBACK_SPEC}"
    readme = SPEC_README.read_text(encoding="utf-8")
    assert "contracts/pollard-skaffen-feedback-0.1.md" in readme

    text = FEEDBACK_SPEC.read_text(encoding="utf-8")
    required_terms = (
        "pollard-skaffen-feedback/0.1",
        "Alephspect",
        "Alephrank",
        "Clavain",
        "FluxBench",
        "summary_id",
        "payload_sha256",
        "alephspect:<summary_id>",
        "alephspect_window",
        "cohort_size",
        "coverage_rate",
        "missing_data_rate",
        "selection_bias_notes",
        "model_family",
        "task_class",
        "observed_rate - baseline_rate",
        "lower_is_better",
        "higher_is_better",
        "### 5.1 Hard Payload Rejection",
        "### 5.2 Statistical Sufficiency Thresholds",
        "Emit NO Outcome Receipt",
        "0.80",
        "0.20",
        "cohort_size < 10",
        "inconclusive",
        "Zero Raw Trajectory Ingestion",
        "Read-Only Authority Boundary",
    )
    for term in required_terms:
        assert term in text, f"feedback spec missing required term {term!r}"

    # P3-10: ensure the old verbatim vs alephspect: prefix contradiction is gone
    assert "referenced verbatim" not in text

    # Cryptographically verify Section 7 synthetic example payload_sha256 and delta formula
    m = re.search(r"```json\n(.*?)\n```", text, re.DOTALL)
    assert m is not None, "missing Section 7 JSON example block"
    example = json.loads(m.group(1))
    recorded_sha = example["payload_sha256"]
    body = {k: v for k, v in example.items() if k != "payload_sha256"}
    expected_sha = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    ).hexdigest()
    assert recorded_sha == expected_sha
    d_obj = example["defect_escape_delta"]
    assert d_obj["polarity"] in ("lower_is_better", "higher_is_better")
    assert abs(d_obj["delta"] - (d_obj["observed_rate"] - d_obj["baseline_rate"])) <= 1e-9


@pytest.mark.parametrize("label", sorted(HYGIENE_PATTERNS))
def test_new_workflow_and_spec_files_public_hygiene(label: str):
    pattern = HYGIENE_PATTERNS[label]
    targets = [RECORD_CLI, SKILL_MD, COMMAND_MD, FEEDBACK_SPEC]
    offenders: list[str] = []
    for path in targets:
        raw = path.read_bytes()
        assert raw.endswith(b"\n"), f"{path.relative_to(ROOT)} missing trailing newline"
        for lineno, line in enumerate(raw.decode("utf-8").splitlines(), 1):
            if pattern.search(line):
                offenders.append(f"{path.relative_to(ROOT)}:{lineno}")
    assert not offenders, f"{label} matched in public files: {offenders}"


# ---------------------------------------------------------------------------
# 5C Alignment & Opus R2 Non-Blocking P3 Closure Tests (1-step init, N-A, N-C)
# ---------------------------------------------------------------------------


def test_5c_init_one_step_post_decision_receipt_and_validation(tmp_path: Path):
    """5C: init captures a ratified post-decision receipt in 1 step, validates fail-closed, and renders brief.md."""
    src_dir, _ = _write_source_doc(tmp_path / "ext-src", "evidence.md")

    # 1. Full 1-step post-decision capture with all 6 decision flags
    case_dir = tmp_path / "post-dec-1"
    rc, payload, stderr = _run_cli(
        "init",
        "--out-dir",
        str(case_dir),
        "--id",
        "POLL-5C-1",
        "--owner",
        "architecture-lead",
        "--insight-ref",
        "BEAD-501",
        "--question",
        "Should Pollard run primarily as a post-decision receipt tracker?",
        "--as-of",
        "2026-12-20T01:00:00Z",
        "--decision-status",
        "approved",
        "--decision-receipt-id",
        "DEC-5C-501",
        "--decided-at",
        "2026-12-20T00:45:00Z",
        "--decision-authority",
        "platform-council",
        "--decided-by",
        "architecture-lead",
        "--decision-evidence-ref",
        "citadel:DEC-5C-501",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "evidence.md#L1-L3",
    )
    assert rc == 0, (payload, stderr)
    assert payload["ok"] is True
    assert payload["validation"]["ok"] is True
    assert payload["validation"]["sources_verified"] is True
    assert payload["validation"]["accounting"]["brief_verified"] is True
    assert payload["validation"]["warnings"] == []

    rec_path = case_dir / "record.json"
    brief_text = (case_dir / "brief.md").read_text(encoding="utf-8")
    rec_lines = rec_path.read_text(encoding="utf-8").splitlines()
    assert 40 <= len(rec_lines) <= 90, f"expected compact record, got {len(rec_lines)} lines"

    rec = json.loads(rec_path.read_text(encoding="utf-8"))
    assert rec["decision"] == {
        "receipt_id": "DEC-5C-501",
        "decided_at": "2026-12-20T00:45:00Z",
        "status": "approved",
        "authority": "platform-council",
    }
    assert rec["adoption"] == "UNKNOWN"
    assert rec["outcome"] == "UNKNOWN"
    assert "## Ratified Decision" in brief_text
    assert "`approved`" in brief_text
    assert "`DEC-5C-501`" in brief_text
    assert "`2026-12-20T00:45:00Z`" in brief_text
    assert "`platform-council`" in brief_text
    assert "`architecture-lead`" in brief_text
    assert "`citadel:DEC-5C-501`" in brief_text
    assert "`pending`" not in brief_text

    # Immediately track adoption -> outcome from the 1-step post-decision record
    r2_path = case_dir / "record.v2.json"
    rc_ad, p_ad, _ = _run_cli(
        "record-adoption",
        str(rec_path),
        "--out",
        str(r2_path),
        "--status",
        "adopted",
        "--receipt-id",
        "PR-501",
        "--evidence-ref",
        "pr:501@deadbeef1234",
        "--as-of",
        "2026-12-20T02:00:00Z",
        "--sources-root",
        str(src_dir),
        "--brief-root",
        str(case_dir),
        "--require-verified-sources",
    )
    assert rc_ad == 0, p_ad
    assert p_ad["validation"]["warnings"] == []

    r3_path = case_dir / "record.v3.json"
    rc_out, p_out, _ = _run_cli(
        "record-outcome",
        str(r2_path),
        "--out",
        str(r3_path),
        "--status",
        "helped",
        "--receipt-id",
        "ALSP-501",
        "--evidence-ref",
        "alephspect:ALSP-501",
        "--as-of",
        "2026-12-20T03:00:00Z",
        "--sources-root",
        str(src_dir),
        "--brief-root",
        str(case_dir),
        "--require-verified-sources",
    )
    assert rc_out == 0, p_out

    # 2. --decided-by satisfies decision.authority when --decision-authority is omitted,
    #    and --decided-at defaults to as_of when omitted.
    case_by = tmp_path / "post-dec-by"
    rc_by, p_by, _ = _run_cli(
        "init",
        "--out-dir",
        str(case_by),
        "--id",
        "POLL-5C-2",
        "--owner",
        "ops-lead",
        "--question",
        "Does --decided-by populate decision.authority?",
        "--as-of",
        "2026-12-20T01:30:00Z",
        "--decision-status",
        "approved",
        "--decision-receipt-id",
        "DEC-5C-502",
        "--decided-by",
        "ops-lead",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "evidence.md#L1-L2",
    )
    assert rc_by == 0, p_by
    rec_by = json.loads((case_by / "record.json").read_text(encoding="utf-8"))
    assert rec_by["decision"] == {
        "receipt_id": "DEC-5C-502",
        "decided_at": "2026-12-20T01:30:00Z",
        "status": "approved",
        "authority": "ops-lead",
    }

    # 3. Incomplete decision flags fail closed with zero orphaned directories
    for label, partial_flags in (
        ("status_only", ["--decision-status", "approved"]),
        ("receipt_only", ["--decision-receipt-id", "DEC-ONLY"]),
        ("decided_by_only", ["--decided-by", "ops-lead"]),
        ("authority_only", ["--decision-authority", "ops-lead"]),
        ("decided_at_only", ["--decided-at", "2026-12-20T00:00:00Z"]),
        ("evidence_only", ["--decision-evidence-ref", "citadel:1"]),
        (
            "missing_authority",
            ["--decision-status", "approved", "--decision-receipt-id", "DEC-NOAUTH"],
        ),
    ):
        bad_dir = tmp_path / f"partial-{label}"
        rc_p, p_p, _ = _run_cli(
            "init",
            "--out-dir",
            str(bad_dir),
            "--id",
            "POLL-5C-BAD",
            "--owner",
            "ops-lead",
            "--question",
            "Incomplete decision?",
            *partial_flags,
            "--sources-root",
            str(src_dir),
            "--source-file",
            "evidence.md#L1-L2",
        )
        assert rc_p == 1, (label, p_p)
        assert p_p["ok"] is False
        assert "incomplete decision receipt" in p_p["error"]
        assert not bad_dir.exists()

    # 4. decided_at > as_of fails closed with zero orphaned directories
    future_dir = tmp_path / "future-dec"
    rc_f, p_f, _ = _run_cli(
        "init",
        "--out-dir",
        str(future_dir),
        "--id",
        "POLL-5C-FUT",
        "--owner",
        "ops-lead",
        "--question",
        "Future decision?",
        "--as-of",
        "2026-12-20T01:00:00Z",
        "--decision-status",
        "approved",
        "--decision-receipt-id",
        "DEC-FUT",
        "--decision-authority",
        "ops-lead",
        "--decided-at",
        "2026-12-20T02:00:00Z",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "evidence.md#L1-L2",
    )
    assert rc_f == 1
    assert p_f["ok"] is False
    assert "cannot postdate record as_of" in p_f["error"]
    assert not future_dir.exists()

    # 5. Disallowed control/bidi chars in decision flags fail closed
    ctrl_dir = tmp_path / "ctrl-dec"
    rc_c, p_c, _ = _run_cli(
        "init",
        "--out-dir",
        str(ctrl_dir),
        "--id",
        "POLL-5C-CTRL",
        "--owner",
        "ops-lead",
        "--question",
        "Control char in decision?",
        "--decision-status",
        "approved",
        "--decision-receipt-id",
        "DEC-1",
        "--decision-authority",
        "ops-lead",
        "--decision-evidence-ref",
        "citadel:1\u202e2",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "evidence.md#L1",
    )
    assert rc_c == 1 and "disallowed Unicode" in p_c["error"]
    assert not ctrl_dir.exists()


def test_opus_na_decision_before_adoption_on_record_decision_and_revise(tmp_path: Path):
    """N-A: record-decision/revise enforce decision.decided_at <= adoption.observed_at unless --allow-redecision-after-adoption."""
    case_dir = tmp_path / "opus-na"
    src_dir, _ = _write_source_doc(case_dir, "doc.md")
    assert _run_cli(
        "init",
        "--out-dir",
        str(case_dir),
        "--id",
        "POLL-NA-1",
        "--owner",
        "ops-lead",
        "--question",
        "Enforce decision before adoption?",
        "--as-of",
        "2026-12-20T10:00:00Z",
        "--decision-status",
        "approved",
        "--decision-receipt-id",
        "DEC-1",
        "--decision-authority",
        "ops-lead",
        "--decided-at",
        "2026-12-20T10:00:00Z",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "doc.md#L1-L2",
    )[0] == 0

    r1 = case_dir / "record.json"
    r2 = case_dir / "r2-adopted.json"
    assert _run_cli(
        "record-adoption",
        str(r1),
        "--out",
        str(r2),
        "--status",
        "adopted",
        "--receipt-id",
        "AD-1",
        "--evidence-ref",
        "pr:10@abc",
        "--as-of",
        "2026-12-20T11:00:00Z",
        "--observed-at",
        "2026-12-20T11:00:00Z",
    )[0] == 0

    # 1. record-decision --supersede --decided-at <after adoption> FAILS CLOSED without override
    r3_fail = case_dir / "r3-fail.json"
    rc_fail, p_fail, _ = _run_cli(
        "record-decision",
        str(r2),
        "--out",
        str(r3_fail),
        "--supersede",
        "--receipt-id",
        "DEC-2",
        "--status",
        "approved",
        "--authority",
        "ops-lead",
        "--as-of",
        "2026-12-20T12:00:00Z",
        "--decided-at",
        "2026-12-20T12:00:00Z",
    )
    assert rc_fail == 1
    assert p_fail["ok"] is False
    assert "--allow-redecision-after-adoption" in p_fail["error"]
    assert not r3_fail.exists()

    # Also fails when --decided-at is omitted and defaults to new_as_of (> adoption.observed_at)
    rc_def, p_def, _ = _run_cli(
        "record-decision",
        str(r2),
        "--out",
        str(r3_fail),
        "--supersede",
        "--receipt-id",
        "DEC-2B",
        "--status",
        "approved",
        "--authority",
        "ops-lead",
        "--as-of",
        "2026-12-20T12:00:00Z",
    )
    assert rc_def == 1
    assert "--allow-redecision-after-adoption" in p_def["error"]
    assert not r3_fail.exists()

    # 2. record-decision --supersede WITH --allow-redecision-after-adoption SUCCEEDS,
    #    and pollard_validate.py emits decision_after_adoption warning!
    r3_ok = case_dir / "r3-redecided.json"
    rc_ok, p_ok, _ = _run_cli(
        "record-decision",
        str(r2),
        "--out",
        str(r3_ok),
        "--supersede",
        "--allow-redecision-after-adoption",
        "--receipt-id",
        "DEC-2",
        "--status",
        "approved",
        "--authority",
        "ops-lead",
        "--as-of",
        "2026-12-20T12:00:00Z",
        "--decided-at",
        "2026-12-20T12:00:00Z",
    )
    assert rc_ok == 0, p_ok
    assert p_ok["validation"]["ok"] is True
    assert any(
        "decision_after_adoption" in w for w in p_ok["validation"]["warnings"]
    ), p_ok["validation"]["warnings"]

    # Subsequent record-outcome on a re-decided record still succeeds and preserves the warning
    r4_out = case_dir / "r4-outcome.json"
    rc_out, p_out, _ = _run_cli(
        "record-outcome",
        str(r3_ok),
        "--out",
        str(r4_out),
        "--status",
        "helped",
        "--receipt-id",
        "OUT-1",
        "--evidence-ref",
        "alephspect:OUT-1",
        "--as-of",
        "2026-12-20T13:00:00Z",
    )
    assert rc_out == 0, p_out
    assert any("decision_after_adoption" in w for w in p_out["validation"]["warnings"])

    # 3. Adding a first decision after --allow-without-decision fails closed if decided_at > observed_at
    hist_dir = tmp_path / "opus-na-hist"
    hist_src, _ = _write_source_doc(hist_dir, "doc.md")
    assert _run_cli(
        "init",
        "--out-dir",
        str(hist_dir),
        "--id",
        "POLL-NA-HIST",
        "--owner",
        "ops-lead",
        "--question",
        "First decision after historical adoption?",
        "--as-of",
        "2026-12-20T10:00:00Z",
        "--sources-root",
        str(hist_src),
        "--source-file",
        "doc.md#L1-L2",
    )[0] == 0
    hist_ad = hist_dir / "ad.json"
    assert _run_cli(
        "record-adoption",
        str(hist_dir / "record.json"),
        "--out",
        str(hist_ad),
        "--allow-without-decision",
        "--status",
        "adopted",
        "--receipt-id",
        "AD-HIST",
        "--evidence-ref",
        "pr:hist",
        "--as-of",
        "2026-12-20T11:00:00Z",
        "--observed-at",
        "2026-12-20T11:00:00Z",
    )[0] == 0

    rc_h_fail, p_h_fail, _ = _run_cli(
        "record-decision",
        str(hist_ad),
        "--out",
        str(hist_dir / "dec-late-fail.json"),
        "--receipt-id",
        "DEC-LATE",
        "--status",
        "approved",
        "--authority",
        "ops-lead",
        "--as-of",
        "2026-12-20T12:00:00Z",
        "--decided-at",
        "2026-12-20T12:00:00Z",
    )
    assert rc_h_fail == 1
    assert "--allow-redecision-after-adoption" in p_h_fail["error"]

    # Backdated decision <= adoption.observed_at succeeds cleanly with 0 decision_after_adoption warnings
    rc_h_pre, p_h_pre, _ = _run_cli(
        "record-decision",
        str(hist_ad),
        "--out",
        str(hist_dir / "dec-pre-ok.json"),
        "--receipt-id",
        "DEC-PRE",
        "--status",
        "approved",
        "--authority",
        "ops-lead",
        "--as-of",
        "2026-12-20T12:00:00Z",
        "--decided-at",
        "2026-12-20T10:30:00Z",
    )
    assert rc_h_pre == 0, p_h_pre
    assert not any("decision_after_adoption" in w for w in p_h_pre["validation"]["warnings"])

    # 4. revise subcommand also enforces decision.decided_at <= adoption.observed_at unless overridden
    rc_rev_fail, p_rev_fail, _ = _run_cli(
        "revise",
        str(r2),
        "--out",
        str(case_dir / "rev-fail.json"),
        "--supersede",
        "--decision-receipt-id",
        "DEC-REV",
        "--decision-status",
        "approved",
        "--decision-authority",
        "ops-lead",
        "--as-of",
        "2026-12-20T12:00:00Z",
        "--decided-at",
        "2026-12-20T12:00:00Z",
    )
    assert rc_rev_fail == 1
    assert "--allow-redecision-after-adoption" in p_rev_fail["error"]
    assert not (case_dir / "rev-fail.json").exists()

    rc_rev_ok, p_rev_ok, _ = _run_cli(
        "revise",
        str(r2),
        "--out",
        str(case_dir / "rev-ok.json"),
        "--supersede",
        "--allow-redecision-after-adoption",
        "--decision-receipt-id",
        "DEC-REV",
        "--decision-status",
        "approved",
        "--decision-authority",
        "ops-lead",
        "--as-of",
        "2026-12-20T12:00:00Z",
        "--decided-at",
        "2026-12-20T12:00:00Z",
    )
    assert rc_rev_ok == 0, p_rev_ok
    assert any("decision_after_adoption" in w for w in p_rev_ok["validation"]["warnings"])


def test_opus_nc_escape_raw_html_lt_in_brief_prose(tmp_path: Path):
    """N-C: Escape '<' as '&lt;' in brief.md prose fields so raw HTML tags/comments cannot inject or hide sections."""
    src_dir, _ = _write_source_doc(tmp_path / "src", "doc.md")
    case_dir = tmp_path / "html-escape"

    rc, payload, _ = _run_cli(
        "init",
        "--out-dir",
        str(case_dir),
        "--id",
        "POLL-NC-1",
        "--owner",
        "ops-lead",
        "--question",
        "<h1>Injected Heading</h1>",
        "--recommendation",
        "<!-- hide downstream sections",
        "--claim",
        "Latency stays < 10ms even with <script>alert(1)</script>.",
        "--limit",
        "<!-- hide limits --> and <div>raw</div>",
        "--prediction",
        "<img src=x onerror=alert(1)> stays inert",
        "--falsifier",
        "<!-- hide falsifier",
        "--next-check",
        "Inspect <b>bold</b> output",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "doc.md#L1-L2",
    )
    assert rc == 0, payload
    brief_text = (case_dir / "brief.md").read_text(encoding="utf-8")

    # Every '<' in prose fields is escaped as '&lt;'
    for expected in (
        "&lt;h1>Injected Heading&lt;/h1>",
        "&lt;!-- hide downstream sections",
        "Latency stays &lt; 10ms even with &lt;script>alert(1)&lt;/script>.",
        "&lt;!-- hide limits --> and &lt;div>raw&lt;/div>",
        "&lt;img src=x onerror=alert(1)> stays inert",
        "&lt;!-- hide falsifier",
        "Inspect &lt;b>bold&lt;/b> output",
    ):
        assert expected in brief_text, f"missing escaped HTML {expected!r} in brief.md"

    # Zero raw HTML tags or comment openers appear anywhere in brief.md
    for forbidden in ("<h1>", "</h1>", "<!--", "<script>", "<div>", "<img ", "<b>"):
        assert forbidden not in brief_text, f"raw HTML {forbidden!r} leaked into brief.md"

    # JSON record retains unescaped source prose
    rec = json.loads((case_dir / "record.json").read_text(encoding="utf-8"))
    assert rec["question"] == "<h1>Injected Heading</h1>"
    assert rec["recommendation"]["summary"] == "<!-- hide downstream sections"

    # Combined Markdown heading prefix + HTML tag escapes BOTH
    combo_dir = tmp_path / "html-md-combo"
    rc_c, p_c, _ = _run_cli(
        "init",
        "--out-dir",
        str(combo_dir),
        "--id",
        "POLL-NC-2",
        "--owner",
        "ops-lead",
        "--question",
        "## <h1>Combo</h1>",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "doc.md#L1",
    )
    assert rc_c == 0, p_c
    combo_brief = (combo_dir / "brief.md").read_text(encoding="utf-8")
    assert r"\## &lt;h1>Combo&lt;/h1>" in combo_brief
    assert "<h1>" not in combo_brief


def test_5c_skill_and_command_post_decision_alignment():
    """Verify 5C two-stage framing and 1-step post-decision capture guidance in SKILL.md and commands/pollard.md."""
    _, s_body = _parse_frontmatter(SKILL_MD)
    _, c_body = _parse_frontmatter(COMMAND_MD)

    cli_ref_body = (ROOT / "skills" / "pollard-brief" / "references" / "cli-procedures.md").read_text(encoding="utf-8")
    for token in (
        "5C",
        "Stage 1",
        "Stage 2",
        "interactive",
        "post-decision",
        "--decision-status",
        "--decision-receipt-id",
        "--decided-by",
        "--decision-authority",
        "--decision-evidence-ref",
        "decision: null",
        "pollard_outcome_collect.py",
        "pollard-skaffen-feedback-0.1.md",
        "--allow-redecision-after-adoption",
        "decision_after_adoption",
        "PARKED",
    ):
        assert token in cli_ref_body, f"skills/pollard-brief/references/cli-procedures.md missing 5C token {token!r}"

    for token in (
        "5C",
        "Stage 1",
        "Stage 2",
        "interactive",
        "post-decision",
        "--decision-status",
        "decision: null",
        "pollard_outcome_collect.py",
        "pollard-skaffen-feedback-0.1.md",
        "PARKED",
    ):
        assert token in c_body, f"commands/pollard.md missing 5C token {token!r}"


def test_look_back_first_guidance_in_skill_and_command():
    """Verify the pre-Stage-1 look-back check appears before Stage 1 in SKILL.md and commands/pollard.md."""
    _, s_body = _parse_frontmatter(SKILL_MD)
    _, c_body = _parse_frontmatter(COMMAND_MD)

    s_lower = s_body.lower()
    c_lower = c_body.lower()
    look_back_h2 = re.search(r"^##\s+.*look back first", s_lower, re.M)
    deliberation_h2 = re.search(r"^##\s+.*outside reader", s_lower, re.M)
    assert look_back_h2 and deliberation_h2
    assert look_back_h2.start() < deliberation_h2.start()
    for token in (
        "already been decided",
        "really used",
        "not found",
        "where you looked",
        "already made decision",
    ):
        assert token in s_lower, f"skills/pollard-brief/SKILL.md missing look-back token {token!r}"

    assert "look back first" in c_lower
    assert c_lower.index("look back first") < c_lower.index("stage 1 — pre-decision")
    for token in (
        "already decided",
        "really used",
        "where you looked",
        "already made decision",
    ):
        assert token in c_lower, f"commands/pollard.md missing look-back token {token!r}"


def test_check_by_flag_init_revise_record_decision_and_survival(tmp_path: Path):
    """--check-by works on init, revise, and record-decision, rejects invalid dates, and survives later revisions."""
    src_dir, _ = _write_source_doc(tmp_path / "src", "evidence.md")

    # 1. init with valid --check-by
    case1 = tmp_path / "case-init"
    rc, payload, stderr = _run_cli(
        "init",
        "--out-dir",
        str(case1),
        "--id",
        "POLL-CHK-1",
        "--owner",
        "architecture-lead",
        "--question",
        "Should we enable feature X?",
        "--as-of",
        "2026-12-20T00:00:00Z",
        "--decision-status",
        "approved",
        "--decision-receipt-id",
        "DEC-CHK-1",
        "--decision-authority",
        "platform-lead",
        "--check-by",
        "2027-01-15",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "evidence.md#L1-L2",
    )
    assert rc == 0, (payload, stderr)
    rec1_path = case1 / "record.json"
    rec1 = json.loads(rec1_path.read_text(encoding="utf-8"))
    assert rec1["experiment"]["check_by"] == "2027-01-15"
    assert "2027-01-15" in (case1 / "brief.md").read_text(encoding="utf-8")

    # 2. init with invalid --check-by fails closed without creating files
    case_bad = tmp_path / "case-bad"
    rc_bad, payload_bad, _ = _run_cli(
        "init",
        "--out-dir",
        str(case_bad),
        "--id",
        "POLL-CHK-BAD",
        "--owner",
        "architecture-lead",
        "--question",
        "Invalid date?",
        "--check-by",
        "2026-02-29",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "evidence.md#L1-L2",
    )
    assert rc_bad == 1
    assert payload_bad["ok"] is False
    assert not case_bad.exists()

    # 3. check_by survives record-adoption and record-outcome
    rec2_path = case1 / "record.v2.json"
    rc_ad, p_ad, _ = _run_cli(
        "record-adoption",
        str(rec1_path),
        "--out",
        str(rec2_path),
        "--as-of",
        "2026-12-21T00:00:00Z",
        "--status",
        "adopted",
        "--receipt-id",
        "PR-CHK-1",
        "--evidence-ref",
        "pr:1@abcdef12",
        "--sources-root",
        str(src_dir),
        "--brief-root",
        str(case1),
    )
    assert rc_ad == 0, p_ad
    assert json.loads(rec2_path.read_text(encoding="utf-8"))["experiment"]["check_by"] == "2027-01-15"

    rec3_path = case1 / "record.v3.json"
    rc_out, p_out, _ = _run_cli(
        "record-outcome",
        str(rec2_path),
        "--out",
        str(rec3_path),
        "--as-of",
        "2026-12-22T00:00:00Z",
        "--status",
        "helped",
        "--receipt-id",
        "EVAL-CHK-1",
        "--evidence-ref",
        "alephspect:summary-1",
        "--sources-root",
        str(src_dir),
        "--brief-root",
        str(case1),
    )
    assert rc_out == 0, p_out
    assert json.loads(rec3_path.read_text(encoding="utf-8"))["experiment"]["check_by"] == "2027-01-15"

    # 4. record-decision with --check-by and revise with --check-by
    case2 = tmp_path / "case-dec"
    rc_i2, p_i2, _ = _run_cli(
        "init",
        "--out-dir",
        str(case2),
        "--id",
        "POLL-CHK-2",
        "--owner",
        "ops-lead",
        "--question",
        "Should we enable feature Y?",
        "--as-of",
        "2026-12-20T00:00:00Z",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "evidence.md#L1-L2",
    )
    assert rc_i2 == 0, p_i2
    c2_v1 = case2 / "record.json"
    assert "check_by" not in json.loads(c2_v1.read_text(encoding="utf-8"))["experiment"]

    c2_v2 = case2 / "record.v2.json"
    rc_d2, p_d2, _ = _run_cli(
        "record-decision",
        str(c2_v1),
        "--out",
        str(c2_v2),
        "--as-of",
        "2026-12-21T00:00:00Z",
        "--receipt-id",
        "DEC-CHK-2",
        "--status",
        "approved",
        "--authority",
        "ops-lead",
        "--check-by",
        "2027-02-01",
        "--sources-root",
        str(src_dir),
        "--brief-root",
        str(case2),
    )
    assert rc_d2 == 0, p_d2
    assert json.loads(c2_v2.read_text(encoding="utf-8"))["experiment"]["check_by"] == "2027-02-01"

    c2_v3 = case2 / "record.v3.json"
    rc_r3, p_r3, _ = _run_cli(
        "revise",
        str(c2_v2),
        "--out",
        str(c2_v3),
        "--as-of",
        "2026-12-22T00:00:00Z",
        "--check-by",
        "2027-03-01",
        "--sources-root",
        str(src_dir),
        "--brief-root",
        str(case2),
    )
    assert rc_r3 == 0, p_r3
    assert json.loads(c2_v3.read_text(encoding="utf-8"))["experiment"]["check_by"] == "2027-03-01"

    # Invalid --check-by on revise fails closed
    rc_rbad, p_rbad, _ = _run_cli(
        "revise",
        str(c2_v3),
        "--out",
        str(case2 / "record.bad.json"),
        "--check-by",
        "2027-02-30",
    )
    assert rc_rbad == 1
    assert p_rbad["ok"] is False
    assert not (case2 / "record.bad.json").exists()


def test_due_subcommand_filters_revisions_broken_and_symlinks(tmp_path: Path):
    """due lists due & undated decided records with UNKNOWN outcome, deduplicates by latest as_of, skips broken/non-Pollard/symlinks."""
    src_dir, _ = _write_source_doc(tmp_path / "src", "evidence.md")
    scan_dir = tmp_path / "records"
    scan_dir.mkdir()

    def _make_rec(
        subdir: str,
        rec_id: str,
        *,
        as_of: str = "2026-12-01T00:00:00Z",
        owner: str = "architecture-lead",
        question: str = "Should we adopt option A?",
        falsifier: str = "Revert if error rate rises.",
        decided: bool = True,
        check_by: str | None = None,
        record_outcome: bool = False,
        out_name: str = "record.json",
    ) -> Path:
        cdir = scan_dir / subdir
        cmd = [
            "init",
            "--out-dir",
            str(cdir),
            "--record",
            str(cdir / out_name),
            "--id",
            rec_id,
            "--owner",
            owner,
            "--question",
            question,
            "--falsifier",
            falsifier,
            "--as-of",
            as_of,
            "--sources-root",
            str(src_dir),
            "--source-file",
            "evidence.md#L1-L2",
        ]
        if decided:
            cmd.extend([
                "--decision-status",
                "approved",
                "--decision-receipt-id",
                f"DEC-{rec_id}",
                "--decision-authority",
                "tech-lead",
            ])
        if check_by is not None:
            cmd.extend(["--check-by", check_by])
        rc, p, err = _run_cli(*cmd)
        assert rc == 0, (rec_id, p, err)
        rec_path = cdir / out_name
        if record_outcome:
            v2 = cdir / f"{out_name}.v2.json"
            rc2, p2, _ = _run_cli(
                "record-adoption",
                str(rec_path),
                "--out",
                str(v2),
                "--as-of",
                "2026-12-02T00:00:00Z",
                "--status",
                "adopted",
                "--receipt-id",
                f"PR-{rec_id}",
                "--evidence-ref",
                "pr:1@deadbeef",
                "--sources-root",
                str(src_dir),
                "--brief-root",
                str(cdir),
            )
            assert rc2 == 0, p2
            v3 = cdir / f"{out_name}.v3.json"
            rc3, p3, _ = _run_cli(
                "record-outcome",
                str(v2),
                "--out",
                str(v3),
                "--as-of",
                "2026-12-03T00:00:00Z",
                "--status",
                "helped",
                "--receipt-id",
                f"OUT-{rec_id}",
                "--evidence-ref",
                "alephspect:w51",
                "--sources-root",
                str(src_dir),
                "--brief-root",
                str(cdir),
            )
            assert rc3 == 0, p3
            # Remove intermediate files so this helper tests a single closed record
            rec_path.unlink()
            v2.unlink()
            return v3
        return rec_path

    # 1. Due (past date)
    p_past = _make_rec("due-past", "POLL-DUE-PAST", check_by="2026-12-10", owner="ops-lead", question="Past check?", falsifier="Falsifier past.")
    # 2. Due on the day
    p_today = _make_rec("due-today", "POLL-DUE-TODAY", check_by="2026-12-26", owner="infra-lead", question="Today check?", falsifier="Falsifier today.")
    # 3. Not due (future date)
    _make_rec("not-due", "POLL-NOT-DUE", check_by="2027-01-10")
    # 4. Missing check_by (decided, UNKNOWN outcome)
    p_missing = _make_rec("missing-date", "POLL-NO-DATE", check_by=None, owner="data-lead", question="Undated check?", falsifier="Falsifier undated.")
    # 5. No decision (with and without check_by)
    _make_rec("no-dec-dated", "POLL-NODEC-1", decided=False, check_by="2026-12-01")
    _make_rec("no-dec-undated", "POLL-NODEC-2", decided=False, check_by=None)
    # 6. Outcome already recorded (with and without check_by)
    _make_rec("done-dated", "POLL-DONE-1", check_by="2026-12-01", record_outcome=True)
    _make_rec("done-undated", "POLL-DONE-2", check_by=None, record_outcome=True)

    # 7. Several revisions of same id: v1 due, v2 outcome recorded -> excluded
    rev_closed_v1 = _make_rec("rev-closed", "POLL-REV-CLOSED", as_of="2026-12-01T00:00:00Z", check_by="2026-12-05")
    rev_closed_v2 = rev_closed_v1.parent / "record.v2.json"
    rc_rc2, p_rc2, _ = _run_cli(
        "revise",
        str(rev_closed_v1),
        "--out",
        str(rev_closed_v2),
        "--as-of",
        "2026-12-15T00:00:00Z",
        "--adoption-status",
        "adopted",
        "--adoption-receipt-id",
        "PR-RC",
        "--adoption-evidence-ref",
        "pr:rc@1234",
        "--outcome-status",
        "helped",
        "--outcome-receipt-id",
        "OUT-RC",
        "--outcome-evidence-ref",
        "alephspect:rc",
        "--sources-root",
        str(src_dir),
        "--brief-root",
        str(rev_closed_v1.parent),
    )
    assert rc_rc2 == 0, p_rc2

    # 8. Several revisions of same id: v1 missing check_by, v2 adds due check_by -> only v2 counted in due
    rev_upd_v1 = _make_rec("rev-upd", "POLL-REV-UPD", as_of="2026-12-01T00:00:00Z", check_by=None, falsifier="Falsifier rev.")
    rev_upd_v2 = rev_upd_v1.parent / "record.v2.json"
    rc_ru2, p_ru2, _ = _run_cli(
        "revise",
        str(rev_upd_v1),
        "--out",
        str(rev_upd_v2),
        "--as-of",
        "2026-12-05T00:00:00Z",
        "--check-by",
        "2026-12-20",
        "--sources-root",
        str(src_dir),
        "--brief-root",
        str(rev_upd_v1.parent),
    )
    assert rc_ru2 == 0, p_ru2

    # 9. Non-Pollard JSON files (skipped silently, not broken)
    (scan_dir / "package.json").write_text('{"name": "demo", "version": "1.0.0"}\n', encoding="utf-8")
    (scan_dir / "list.json").write_text("[1, 2, 3]\n", encoding="utf-8")

    # 10. Broken JSON and invalid Pollard record
    (scan_dir / "broken-syntax.json").write_text("{not valid json\n", encoding="utf-8")
    (scan_dir / "broken-record.json").write_text('{"schema_version": "pollard/0.2", "id": "BAD"}\n', encoding="utf-8")
    expected_broken = 2
    locked_file: Path | None = None
    if os.geteuid() != 0:
        locked_file = scan_dir / "unreadable.json"
        locked_file.write_text('{"schema_version": "pollard/0.2"}\n', encoding="utf-8")
        locked_file.chmod(0)
        expected_broken += 1

    # 11. Symlinks (file and directory) pointing to an external due record — must NOT be followed
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_rec = json.loads(p_past.read_text(encoding="utf-8"))
    outside_rec["id"] = "POLL-SYMLINK-SECRET"
    (outside / "secret.json").write_text(json.dumps(outside_rec, indent=2) + "\n", encoding="utf-8")
    (scan_dir / "link-file.json").symlink_to(outside / "secret.json")
    (scan_dir / "link-dir").symlink_to(outside)

    try:
        rc_due, payload_due, stderr_due = _run_cli("due", str(scan_dir), "--as-of", "2026-12-26")
        assert rc_due == 0, (payload_due, stderr_due)
        assert payload_due["ok"] is True
        assert payload_due["command"] == "due"
        assert payload_due["as_of"] == "2026-12-26"
        assert payload_due["skipped_broken"] == expected_broken

        due_by_id = {item["id"]: item for item in payload_due["due"]}
        missing_by_id = {item["id"]: item for item in payload_due["missing_check_by"]}

        assert set(due_by_id.keys()) == {"POLL-DUE-PAST", "POLL-DUE-TODAY", "POLL-REV-UPD"}
        assert set(missing_by_id.keys()) == {"POLL-NO-DATE"}
        assert "POLL-SYMLINK-SECRET" not in due_by_id
        assert "POLL-REV-CLOSED" not in due_by_id
        assert "POLL-NOT-DUE" not in due_by_id
        assert "POLL-NODEC-1" not in due_by_id
        assert "POLL-DONE-1" not in due_by_id

        # Check all required fields on each item
        assert due_by_id["POLL-DUE-PAST"] == {
            "id": "POLL-DUE-PAST",
            "owner": "ops-lead",
            "question": "Past check?",
            "check_by": "2026-12-10",
            "falsifier": "Falsifier past.",
            "path": str(p_past),
        }
        assert due_by_id["POLL-DUE-TODAY"]["check_by"] == "2026-12-26"
        assert due_by_id["POLL-DUE-TODAY"]["path"] == str(p_today)
        assert due_by_id["POLL-REV-UPD"]["path"] == str(rev_upd_v2)
        assert missing_by_id["POLL-NO-DATE"] == {
            "id": "POLL-NO-DATE",
            "owner": "data-lead",
            "question": "Undated check?",
            "check_by": None,
            "falsifier": "Falsifier undated.",
            "path": str(p_missing),
        }

        # Direct symlink path arg is also not followed
        rc_sym, p_sym, _ = _run_cli("due", str(scan_dir / "link-file.json"), "--as-of", "2026-12-26")
        assert rc_sym == 0, p_sym
        assert p_sym["due"] == []
        assert p_sym["missing_check_by"] == []

        # Human-readable output exits 0 and shows all required fields and broken count
        proc_txt = subprocess.run(
            [sys.executable, str(RECORD_CLI), "due", str(scan_dir), "--as-of", "2026-12-26"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc_txt.returncode == 0, proc_txt.stderr
        for tok in (
            "POLL-DUE-PAST",
            "ops-lead",
            "Past check?",
            "2026-12-10",
            "Falsifier past.",
            str(p_past),
            "POLL-NO-DATE",
            f"{expected_broken} broken",
        ):
            assert tok in proc_txt.stdout, (tok, proc_txt.stdout)

        # Empty directory exits 0 with nothing due
        empty_dir = tmp_path / "empty"
        empty_dir.mkdir()
        rc_empty, p_empty, _ = _run_cli("due", str(empty_dir), "--as-of", "2026-12-26")
        assert rc_empty == 0, p_empty
        assert p_empty["due"] == []
        assert p_empty["missing_check_by"] == []
        assert p_empty["skipped_broken"] == 0

        # Invalid --as-of fails closed
        rc_inv, p_inv, _ = _run_cli("due", str(empty_dir), "--as-of", "2026-02-29")
        assert rc_inv == 1
        assert p_inv["ok"] is False
    finally:
        if locked_file is not None:
            locked_file.chmod(stat.S_IRUSR | stat.S_IWUSR)

    # Skill and CLI reference mention check_by and weekly due
    cli_ref_text = (ROOT / "skills" / "pollard-brief" / "references" / "cli-procedures.md").read_text(encoding="utf-8")
    skill_text = SKILL_MD.read_text(encoding="utf-8")
    assert "check_by" in skill_text and "due" in skill_text and "weekly" in skill_text.lower()
    assert "check_by" in cli_ref_text and "due" in cli_ref_text and "weekly" in cli_ref_text.lower()


def test_cross_lab_reader_selection_guidance_in_skill_command_and_cli_ref():
    """Verify outside-reader family guidance appears once in SKILL.md, commands/pollard.md, and cli-procedures.md."""
    cli_ref = ROOT / "skills" / "pollard-brief" / "references" / "cli-procedures.md"
    for path in (SKILL_MD, COMMAND_MD, cli_ref):
        text = path.read_text(encoding="utf-8")
        lower = text.lower()
        assert lower.count("prefer a gemini reader") == 1, f"{path.relative_to(ROOT)} should state Gemini reader preference once"
        for token in (
            "when claude did the work",
            "reading the material fresh",
            "not told to argue against it",
            "other authors",
            "gemini is unavailable",
            "author's own family",
            "advice, not a replacement",
        ):
            assert token in lower, f"{path.relative_to(ROOT)} missing reader guidance token {token!r}"
        # Commit-message-only benchmark numbers must not leak into user-facing docs
        assert "16.5" not in text and "13.2" not in text


def test_due_rejects_symlinked_parent_preserves_submicrosecond_precision_and_handles_surrogates(
    tmp_path: Path,
):
    """Regression test for R1 findings #1 (symlinked parent), #3 (7th-digit precision & equal-ts tie), #4 (surrogates)."""
    src_dir, _ = _write_source_doc(tmp_path / "src", "evidence.md")
    real_dir = tmp_path / "real"
    real_dir.mkdir()

    def _init_rec(target: Path, rec_id: str, as_of: str, check_by: str) -> Path:
        rc, p, err = _run_cli(
            "init",
            "--out-dir",
            str(target.parent),
            "--record",
            str(target),
            "--id",
            rec_id,
            "--owner",
            "ops-lead",
            "--question",
            "Ship change?",
            "--falsifier",
            "Revert if broken.",
            "--as-of",
            as_of,
            "--check-by",
            check_by,
            "--decision-status",
            "approved",
            "--decision-receipt-id",
            f"DEC-{rec_id}",
            "--decision-authority",
            "tech-lead",
            "--sources-root",
            str(src_dir),
            "--source-file",
            "evidence.md#L1-L2",
        )
        assert rc == 0, (p, err)
        return target

    # 1. Symlinked parent directory pointing to a regular file must NOT be followed
    outside = tmp_path / "outside-parent"
    outside.mkdir()
    outside_rec = _init_rec(outside / "rec.json", "POLL-SYM-PARENT", "2026-12-01T00:00:00Z", "2026-12-10")
    link_parent = tmp_path / "link-parent"
    link_parent.symlink_to(outside)
    rc_sp, p_sp, _ = _run_cli("due", str(link_parent / "rec.json"), "--as-of", "2026-12-26")
    assert rc_sp == 0, p_sp
    assert p_sp["due"] == []
    assert p_sp["missing_check_by"] == []
    assert outside_rec.exists()

    # 2. Sub-microsecond (7th fractional digit) precision: later revision closes outcome
    prec_dir = tmp_path / "prec"
    prec_dir.mkdir()
    rec_early = _init_rec(
        prec_dir / "a-early.json",
        "POLL-PREC-1",
        "2026-12-01T00:00:00.0000001Z",
        "2026-12-10",
    )
    rec_late = prec_dir / "b-late.json"
    # Create a closed revision differing only in the 7th fractional-second digit
    late_data = json.loads(rec_early.read_text(encoding="utf-8"))
    late_data["as_of"] = "2026-12-01T00:00:00.0000002Z"
    late_data["adoption"] = {
        "status": "adopted",
        "receipt_id": "PR-PREC-1",
        "observed_at": "2026-12-01T00:00:00.0000002Z",
        "evidence_ref": "pr:1@deadbeef",
    }
    late_data["outcome"] = {
        "status": "helped",
        "receipt_id": "OUT-PREC-1",
        "observed_at": "2026-12-01T00:00:00.0000002Z",
        "evidence_ref": "metric:ok",
    }
    rec_late.write_text(json.dumps(late_data, indent=2) + "\n", encoding="utf-8")

    rc_fwd, p_fwd, _ = _run_cli("due", str(rec_early), str(rec_late), "--as-of", "2026-12-26")
    rc_rev, p_rev, _ = _run_cli("due", str(rec_late), str(rec_early), "--as-of", "2026-12-26")
    assert rc_fwd == 0 and rc_rev == 0
    assert p_fwd["due"] == [] and p_rev["due"] == []

    # Conflicting equal timestamps must produce identical output in both argument orders (fail-safe: keeps due)
    eq_dir = tmp_path / "equal-ts"
    eq_dir.mkdir()
    eq_open = _init_rec(
        eq_dir / "a-open.json",
        "POLL-EQ-1",
        "2026-12-01T00:00:00.1234567Z",
        "2026-12-10",
    )
    eq_closed = eq_dir / "b-closed.json"
    eq_closed_data = json.loads(eq_open.read_text(encoding="utf-8"))
    eq_closed_data["adoption"] = late_data["adoption"]
    eq_closed_data["outcome"] = late_data["outcome"]
    eq_closed.write_text(json.dumps(eq_closed_data, indent=2) + "\n", encoding="utf-8")

    rc_eq1, p_eq1, _ = _run_cli("due", str(eq_open), str(eq_closed), "--as-of", "2026-12-26")
    rc_eq2, p_eq2, _ = _run_cli("due", str(eq_closed), str(eq_open), "--as-of", "2026-12-26")
    assert rc_eq1 == 0 and rc_eq2 == 0
    assert p_eq1["due"] == p_eq2["due"]
    assert [item["id"] for item in p_eq1["due"]] == ["POLL-EQ-1"]

    # 3. Unpaired Unicode surrogate in a record field is skipped consistently (never aborts plain-text scan)
    surr_dir = tmp_path / "surrogate"
    surr_dir.mkdir()
    good_rec = _init_rec(surr_dir / "good.json", "POLL-GOOD-1", "2026-12-01T00:00:00Z", "2026-12-10")
    raw_surr = good_rec.read_text(encoding="utf-8").replace("POLL-GOOD-1", "POLL-SURR-1").replace(
        "Ship change?", "Bad surrogate \\ud800 question?"
    )
    (surr_dir / "surrogate.json").write_text(raw_surr, encoding="utf-8")

    rc_sj, p_sj, _ = _run_cli("due", str(surr_dir), "--as-of", "2026-12-26")
    assert rc_sj == 0, p_sj
    assert [item["id"] for item in p_sj["due"]] == ["POLL-GOOD-1"]
    assert p_sj["skipped_broken"] == 1

    proc_st = subprocess.run(
        [sys.executable, str(RECORD_CLI), "due", str(surr_dir), "--as-of", "2026-12-26"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_st.returncode == 0, proc_st.stderr
    assert "POLL-GOOD-1" in proc_st.stdout
    assert "POLL-SURR-1" not in proc_st.stdout
    assert "1 broken record skipped" in proc_st.stdout

    # 4. Deeply nested malformed JSON (600 nested arrays) must not abort scan with RecursionError
    deep_dir = tmp_path / "deep-nested"
    deep_dir.mkdir()
    _init_rec(deep_dir / "valid.json", "POLL-DEEP-VALID", "2026-12-01T00:00:00Z", "2026-12-10")
    nested = "[" * 600 + "]" * 600
    (deep_dir / "deep.json").write_text(
        '{"schema_version": "pollard/0.2", "nested": ' + nested + "}\n",
        encoding="utf-8",
    )
    rc_dj, p_dj, err_dj = _run_cli("due", str(deep_dir), "--as-of", "2026-12-26")
    assert rc_dj == 0, (p_dj, err_dj)
    assert [item["id"] for item in p_dj["due"]] == ["POLL-DEEP-VALID"]
    assert p_dj["skipped_broken"] == 1
    proc_dt = subprocess.run(
        [sys.executable, str(RECORD_CLI), "due", str(deep_dir), "--as-of", "2026-12-26"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_dt.returncode == 0, proc_dt.stderr
    assert "POLL-DEEP-VALID" in proc_dt.stdout
    assert "1 broken record skipped" in proc_dt.stdout

    # 5. Equal-timestamp revisions differing only in check_by (due vs future): fail-safe keeps due in both orders
    eq_cb_dir = tmp_path / "equal-check-by"
    (eq_cb_dir / "due").mkdir(parents=True)
    (eq_cb_dir / "future").mkdir(parents=True)
    eq_due = _init_rec(
        eq_cb_dir / "due" / "a-due.json",
        "POLL-EQ-CB",
        "2026-12-01T00:00:00Z",
        "2026-12-20",
    )
    eq_future = _init_rec(
        eq_cb_dir / "future" / "b-future.json",
        "POLL-EQ-CB",
        "2026-12-01T00:00:00Z",
        "2027-01-26",
    )
    rc_cb1, p_cb1, _ = _run_cli("due", str(eq_due), str(eq_future), "--as-of", "2026-12-26")
    rc_cb2, p_cb2, _ = _run_cli("due", str(eq_future), str(eq_due), "--as-of", "2026-12-26")
    assert rc_cb1 == 0 and rc_cb2 == 0
    assert p_cb1["due"] == p_cb2["due"]
    assert [item["check_by"] for item in p_cb1["due"]] == ["2026-12-20"]

    # 6. Duplicate path aliases (relative vs absolute) produce identical display path in both argument orders
    alias_dir = tmp_path / "alias-order"
    alias_dir.mkdir()
    alias_abs = _init_rec(alias_dir / "rec.json", "POLL-ALIAS-1", "2026-12-01T00:00:00Z", "2026-12-10")
    alias_rel = Path("rec.json")
    proc_a1 = subprocess.run(
        [sys.executable, str(RECORD_CLI), "due", str(alias_abs), str(alias_rel), "--as-of", "2026-12-26", "--json"],
        cwd=str(alias_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    proc_a2 = subprocess.run(
        [sys.executable, str(RECORD_CLI), "due", str(alias_rel), str(alias_abs), "--as-of", "2026-12-26", "--json"],
        cwd=str(alias_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_a1.returncode == 0 and proc_a2.returncode == 0
    assert json.loads(proc_a1.stdout) == json.loads(proc_a2.stdout)
