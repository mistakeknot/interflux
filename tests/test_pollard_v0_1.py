"""Synthetic offline tests for pollard/0.1 schema and deterministic validator.

All fixtures are 100% synthetic (created inside pytest tmp_path). Zero network
calls, zero model invocations, zero private files.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "pollard_validate.py"
SPEC = ROOT / "docs" / "spec" / "contracts" / "pollard-0.1.md"

if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import pollard_validate as pv  # noqa: E402


def _write_source(root: Path, rel: str, text: str) -> tuple[Path, str]:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = text.encode("utf-8")
    target.write_bytes(raw)
    return target, hashlib.sha256(raw).hexdigest()


def _base_record(src_sha: str, src2_sha: str | None = None) -> dict:
    sources = [
        {
            "id": "src-doc-1",
            "uri": "notes/doc1.md",
            "version": "v1",
            "sha256": src_sha,
            "assessment": "Synthetic primary benchmark log, pinned at run time.",
        }
    ]
    if src2_sha is not None:
        sources.append(
            {
                "id": "src-doc-2",
                "uri": "notes/doc2.md",
                "version": "v1",
                "sha256": src2_sha,
                "assessment": "Second synthetic log duplicating or extending doc1.",
            }
        )
    return {
        "schema_version": "pollard/0.1",
        "id": "pollard-synth-001",
        "as_of": "2026-12-18T21:00:00Z",
        "owner": "pollard-lead",
        "visibility": "public",
        "question": "Does lazy-loading domain slices cut triage latency without missing P1 bugs?",
        "insight_ref": "INS-SYNTH-42",
        "sources": sources,
        "claims": [
            {
                "id": "CLM-1",
                "statement": "Lazy roster loading reduced median triage tokens by >50% on synthetic fixtures.",
                "kind": "fact",
                "supports": ["src-doc-1@L1-L3"],
                "evidence_kind": "reproduced_test",
                "confidence": "high",
                "counter": [
                    {
                        "id": "OBJ-1",
                        "summary": "Cold-start cache misses on cross-domain PRs may trigger extra slice reads.",
                        "status": "open",
                        "author": "reviewer-a",
                        "model_family": "anthropic",
                        "source_ref": "src-doc-1@L4",
                    }
                ],
                "limits": ["Measured only on synthetic 10-file diffs."],
            }
        ],
        "positions": [
            {
                "id": "POS-1",
                "author": "reviewer-a",
                "stance": "Adopt lazy slices with explicit cross-domain fallback.",
                "prediction": "Cross-domain fallback triggers <15% of runs.",
                "test": "Measure fallback rate across 20 unseen synthetic multi-domain diffs.",
                "model_family": "anthropic",
            },
            {
                "id": "POS-2",
                "author": "reviewer-b",
                "stance": "Keep core index small and audit every dropped domain lens.",
                "prediction": "Zero P1 escapes on unseen multi-domain diffs.",
                "test": "Blind review of 10 seeded multi-domain defects.",
                "model_family": "openai",
            },
        ],
        "recommendation": {
            "id": "REC-1",
            "summary": "Ship lazy roster slices behind a deterministic sync check.",
            "claim_ids": ["CLM-1"],
        },
        "decision": None,
        "experiment": {
            "prediction": "Median triage tokens stay <50% of baseline with 0 P1 escapes.",
            "falsifier": "Any P1 escape attributable to an unloaded slice or >10% human time increase.",
            "owner": "pollard-lead",
            "status": "proposed",
        },
        "adoption": "UNKNOWN",
        "outcome": "UNKNOWN",
    }


def _next_rev(prev: dict, as_of: str = "2026-12-18T21:15:00Z") -> dict:
    nxt = copy.deepcopy(prev)
    nxt["as_of"] = as_of
    return nxt


def test_spec_exists_and_registered():
    assert SPEC.is_file()
    readme = (ROOT / "docs" / "spec" / "README.md").read_text(encoding="utf-8")
    assert "contracts/pollard-0.1.md" in readme


def test_valid_record_passes_with_pinned_sources(tmp_path: Path):
    _, sha = _write_source(
        tmp_path,
        "notes/doc1.md",
        "line 1: baseline\nline 2: lazy slice\nline 3: delta -60%\nline 4: caveat cold start\n",
    )
    rec = _base_record(sha)
    report = pv.validate_record(rec, sources_root=tmp_path)
    assert report["ok"] is True, report["errors"]
    assert report["sources_verified"] is True
    assert report["errors"] == []
    assert report["warnings"] == []
    acc = report["accounting"]
    assert acc["distinct_reviewers"] == 2
    assert acc["distinct_model_families"] == 2
    assert acc["distinct_evidence_origins"] == 1
    assert "numeric_score" not in acc
    assert "consensus" not in acc


def test_omitting_sources_root_warns_and_marks_unverified(tmp_path: Path):
    # S1-6: without --sources-root, hashes are not verified and report must disclose this.
    rec = _base_record("0" * 64)
    report = pv.validate_record(rec)
    assert report["ok"] is True
    assert report["sources_verified"] is False
    assert any("sources_verified=false" in w for w in report["warnings"])

    rec_path = tmp_path / "rec.json"
    rec_path.write_text(json.dumps(rec), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), str(rec_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "sources_verified=false" in proc.stdout
    assert "sources_verified=false" in proc.stderr


def test_previous_null_fails_closed_instead_of_disabling_continuity(tmp_path: Path):
    # S1-1 (P1): --previous file containing JSON `null` MUST fail closed, never skip continuity.
    _, sha = _write_source(tmp_path, "notes/doc1.md", "1\n2\n3\n4\n")
    rec = _base_record(sha)

    r_api = pv.validate_record(rec, previous=None)
    assert r_api["ok"] is False
    assert any("previous record must be a JSON object" in e for e in r_api["errors"])

    rec_path = tmp_path / "rec.json"
    rec_path.write_text(json.dumps(rec), encoding="utf-8")
    null_prev = tmp_path / "prev-null.json"
    null_prev.write_text("null\n", encoding="utf-8")

    proc = subprocess.run(
        [sys.executable, str(SCRIPT), str(rec_path), "--previous", str(null_prev), "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    out = json.loads(proc.stdout)
    assert out["ok"] is False
    assert any("previous record must be a JSON object" in e for e in out["errors"])


def test_malformed_inputs_never_crash_validator_or_cli(tmp_path: Path):
    # S1-2 (P2): unhashable enum values, null uri, NUL/surrogate paths, symlink loops,
    # unreadable files, oversized digits, and deeply nested JSON all return clean reports.
    _, sha = _write_source(tmp_path, "notes/doc1.md", "1\n2\n3\n4\n")

    # 1. Unhashable types in enum fields
    rec_enum = _base_record(sha)
    rec_enum["visibility"] = ["public"]
    rec_enum["claims"][0]["kind"] = {"fact": True}
    rec_enum["claims"][0]["evidence_kind"] = ["reproduced_test"]
    rec_enum["claims"][0]["confidence"] = ["high"]
    rec_enum["claims"][0]["counter"][0]["status"] = ["open"]
    r_enum = pv.validate_record(rec_enum)
    assert r_enum["ok"] is False
    assert len(r_enum["errors"]) >= 5

    # 2. uri: null with --sources-root
    rec_null_uri = _base_record(sha)
    rec_null_uri["sources"][0]["uri"] = None
    r_null = pv.validate_record(rec_null_uri, sources_root=tmp_path)
    assert r_null["ok"] is False

    # 3. NUL byte and lone surrogate in path
    for bad_path in ("notes/bad\x00.md", "notes/bad\ud800.md"):
        rec_p = _base_record(sha)
        rec_p["sources"][0]["uri"] = bad_path
        r_p = pv.validate_record(rec_p, sources_root=tmp_path)
        assert r_p["ok"] is False
        assert any("NUL byte or invalid Unicode surrogate" in e for e in r_p["errors"])

    # 4. Symlink loop
    loop_a = tmp_path / "loop_a"
    loop_b = tmp_path / "loop_b"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)
    rec_loop = _base_record(sha)
    rec_loop["sources"][0]["uri"] = "loop_a"
    r_loop = pv.validate_record(rec_loop, sources_root=tmp_path)
    assert r_loop["ok"] is False
    assert any("cannot resolve" in e for e in r_loop["errors"])

    # 5. Unreadable file (skip permission assertion only if running as root)
    if os.geteuid() != 0:
        unreadable = tmp_path / "locked.md"
        unreadable.write_text("1\n2\n3\n4\n", encoding="utf-8")
        unreadable.chmod(0)
        try:
            rec_lock = _base_record(sha)
            rec_lock["sources"][0]["uri"] = "locked.md"
            r_lock = pv.validate_record(rec_lock, sources_root=tmp_path)
            assert r_lock["ok"] is False
            assert any("cannot read" in e for e in r_lock["errors"])
        finally:
            unreadable.chmod(stat.S_IRUSR | stat.S_IWUSR)

    # 6. 5,000-digit pointer rejected cleanly
    rec_bigptr = _base_record(sha)
    rec_bigptr["claims"][0]["supports"] = [f"src-doc-1@L{'9' * 5000}"]
    r_bigptr = pv.validate_record(rec_bigptr, sources_root=tmp_path)
    assert r_bigptr["ok"] is False
    assert any("invalid pointer" in e for e in r_bigptr["errors"])

    # 7. 5,000-digit JSON integer and deeply nested JSON exit 2 cleanly in CLI --json
    deep_arr = ("[" * 20000) + ("]" * 20000)
    for name, body in (
        ("bigint.json", '{"x": ' + ("9" * 5000) + "}"),
        ("deep.json", deep_arr),
    ):
        p = tmp_path / name
        p.write_text(body, encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), str(p), "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 2
        assert "Traceback" not in proc.stderr
        assert json.loads(proc.stdout)["ok"] is False


def test_hash_mismatch_and_lf_line_counting(tmp_path: Path):
    # S1-5 (P2): form-feed / Unicode line separators must NOT inflate LF line count.
    _, ff_sha = _write_source(tmp_path, "notes/doc1.md", "a\x0cb\x0cc\x0cd\n")
    rec_ff = _base_record(ff_sha)
    rec_ff["claims"][0]["supports"] = ["src-doc-1@L1-L3"]
    rec_ff["claims"][0]["counter"][0]["source_ref"] = "src-doc-1@L4"
    r_ff = pv.validate_record(rec_ff, sources_root=tmp_path)
    assert r_ff["ok"] is False
    assert any("exceeds src-doc-1 line count (1)" in e for e in r_ff["errors"])

    # Exact L1 on CRLF file succeeds; hash mismatch fails
    _, crlf_sha = _write_source(tmp_path, "notes/doc1.md", "l1\r\nl2\r\nl3\r\nl4")
    rec_ok = _base_record(crlf_sha)
    assert pv.validate_record(rec_ok, sources_root=tmp_path)["ok"] is True

    rec_bad_sha = _base_record("0" * 64)
    r_bad = pv.validate_record(rec_bad_sha, sources_root=tmp_path)
    assert r_bad["ok"] is False
    assert any("sha256 mismatch" in e for e in r_bad["errors"])


def test_path_traversal_and_symlink_escape_rejected(tmp_path: Path):
    outside = tmp_path / "outside.txt"
    outside.write_text("secret\nline2\nline3\nline4\n", encoding="utf-8")
    sha = hashlib.sha256(outside.read_bytes()).hexdigest()

    root = tmp_path / "sandbox"
    root.mkdir()
    rec_dotdot = _base_record(sha)
    rec_dotdot["sources"][0]["uri"] = "../outside.txt"
    assert any("escapes --sources-root" in e for e in pv.validate_record(rec_dotdot, sources_root=root)["errors"])

    link = root / "notes" / "escape.md"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(outside)
    rec_sym = _base_record(sha)
    rec_sym["sources"][0]["uri"] = "notes/escape.md"
    assert any("escapes --sources-root" in e for e in pv.validate_record(rec_sym, sources_root=root)["errors"])

    rec_abs = _base_record(sha)
    rec_abs["sources"][0]["uri"] = str(outside)
    assert any("absolute path" in e for e in pv.validate_record(rec_abs, sources_root=root)["errors"])


def test_external_uri_requires_snapshot_path_under_sources_root(tmp_path: Path):
    _, sha = _write_source(tmp_path, "snapshots/ext.txt", "1\n2\n3\n4\n")
    rec = _base_record(sha)
    rec["sources"][0]["uri"] = "https://example.invalid/report"
    assert any("snapshot_path" in e for e in pv.validate_record(rec, sources_root=tmp_path)["errors"])

    rec["sources"][0]["snapshot_path"] = "snapshots/ext.txt"
    assert pv.validate_record(rec, sources_root=tmp_path)["ok"] is True


def test_missing_counter_falsifier_and_role_owners(tmp_path: Path):
    # S1-12: @ check applies to both root.owner and experiment.owner.
    _, sha = _write_source(tmp_path, "notes/doc1.md", "1\n2\n3\n4\n")
    rec1 = _base_record(sha)
    rec1["claims"][0]["counter"] = []
    assert any("at least one counter" in e for e in pv.validate_record(rec1)["errors"])

    rec2 = _base_record(sha)
    rec2["experiment"]["falsifier"] = "   "
    assert any("falsifier" in e for e in pv.validate_record(rec2)["errors"])

    rec3 = _base_record(sha)
    rec3["owner"] = "alice@example.invalid"
    rec3["experiment"]["owner"] = "@bob"
    errs = pv.validate_record(rec3)["errors"]
    assert any("root.owner" in e for e in errs)
    assert any("experiment.owner" in e for e in errs)


def test_adoption_and_outcome_receipts_and_causality(tmp_path: Path):
    # S1-9: rejected+helped and outcome predating adoption are rejected.
    _, sha = _write_source(tmp_path, "notes/doc1.md", "1\n2\n3\n4\n")
    rec = _base_record(sha)
    rec["adoption"] = "adopted"
    rec["outcome"] = {"status": "helped", "receipt_id": "", "observed_at": "bad", "evidence_ref": ""}
    errs = pv.validate_record(rec)["errors"]
    assert any("adoption:" in e for e in errs)
    assert any("outcome.receipt_id" in e for e in errs)

    # Outcome while adoption UNKNOWN fails
    rec_u = _base_record(sha)
    rec_u["outcome"] = {
        "status": "helped",
        "receipt_id": "r1",
        "observed_at": "2026-12-20T00:00:00Z",
        "evidence_ref": "b1",
    }
    assert any("while adoption is still 'UNKNOWN'" in e for e in pv.validate_record(rec_u)["errors"])

    # adoption=rejected with outcome=helped fails; outcome predating adoption fails
    rec_bad = _base_record(sha)
    rec_bad["adoption"] = {
        "status": "rejected",
        "receipt_id": "rcpt-a",
        "observed_at": "2026-12-20T00:00:00Z",
        "evidence_ref": "pr#1",
    }
    rec_bad["outcome"] = {
        "status": "helped",
        "receipt_id": "rcpt-o",
        "observed_at": "2026-12-19T00:00:00Z",
        "evidence_ref": "bench-1",
    }
    errs2 = pv.validate_record(rec_bad)["errors"]
    assert any("rejected" in e and "helped" in e for e in errs2)
    assert any("cannot predate adoption.observed_at" in e for e in errs2)

    # Valid causal receipts (dated <= as_of) pass; post-as_of receipts fail (N-5)
    rec_bad["as_of"] = "2026-12-22T00:00:00Z"
    rec_bad["adoption"]["status"] = "adopted"
    rec_bad["outcome"]["observed_at"] = "2026-12-21T00:00:00Z"
    assert pv.validate_record(rec_bad)["ok"] is True

    # N-5: decision, adoption, and outcome receipts postdating record as_of fail
    rec_future = _base_record(sha)
    rec_future["as_of"] = "2026-12-12T00:00:00Z"
    rec_future["decision"] = {
        "receipt_id": "dec-1",
        "decided_at": "2028-01-01T00:00:00Z",
        "status": "approved",
        "authority": "mk",
    }
    rec_future["adoption"] = {
        "status": "adopted",
        "receipt_id": "rcpt-a",
        "observed_at": "2027-01-01T00:00:00Z",
        "evidence_ref": "pr#1",
    }
    rec_future["outcome"] = {
        "status": "helped",
        "receipt_id": "rcpt-o",
        "observed_at": "2027-02-01T00:00:00Z",
        "evidence_ref": "bench-1",
    }
    errs_future = pv.validate_record(rec_future)["errors"]
    assert any("decision.decided_at: cannot postdate" in e for e in errs_future)
    assert any("adoption.observed_at: cannot postdate" in e for e in errs_future)
    assert any("outcome.observed_at: cannot postdate" in e for e in errs_future)


def test_strict_rfc3339_and_fullmatch_reject_trailing_newlines(tmp_path: Path):
    # S1-8 & S1-11: fullmatch rejects trailing newline; strict RFC 3339 rejects loose ISO forms.
    _, sha = _write_source(tmp_path, "notes/doc1.md", "1\n2\n3\n4\n")
    rec = _base_record(sha)
    rec["id"] = "pollard-synth-001\n"
    rec["sources"][0]["sha256"] = sha + "\n"
    rec["claims"][0]["supports"] = ["src-doc-1@L1\n"]
    errs = pv.validate_record(rec)["errors"]
    assert any("root.id" in e for e in errs)
    assert any("sha256" in e for e in errs)
    assert any("invalid pointer" in e for e in errs)

    for bad_ts in (
        " 2026-12-18T21:00:00Z ",
        "20261218T210000Z",
        "2026-W51-5T21:00:00Z",
        "2026-12-18T21Z",
        "2026-12-18T21:00:00+02:00",
        "2026-02-30T00:00:00Z",
    ):
        rec_ts = _base_record(sha)
        rec_ts["as_of"] = bad_ts
        assert any("root.as_of" in e for e in pv.validate_record(rec_ts)["errors"]), bad_ts


def test_objection_continuity_terminal_chains_dates_and_immutability(tmp_path: Path):
    # S1-3, S1-4, S1-10: terminal removal only, date window + chain walking, id/as_of/summary immutability.
    _, sha = _write_source(tmp_path, "notes/doc1.md", "1\n2\n3\n4\n")
    prev = _base_record(sha)

    # A. Dropping via non-terminal open->deferred MUST fail (S1-3)
    curr_nonterm = _next_rev(prev)
    curr_nonterm["claims"][0]["counter"] = [{"id": "OBJ-2", "summary": "Replacement."}]
    curr_nonterm["status_changes"] = [
        {
            "objection_id": "OBJ-1",
            "from_status": "open",
            "to_status": "deferred",
            "reason": "Deferring for later.",
            "changed_at": "2026-12-18T21:10:00Z",
        }
    ]
    r_nt = pv.validate_record(curr_nonterm, previous=prev)
    assert r_nt["ok"] is False
    assert any("non-terminal status" in e for e in r_nt["errors"])

    # B. Stale 2020 date cannot satisfy 2026 transition (S1-4)
    curr_stale = _next_rev(prev)
    curr_stale["claims"][0]["counter"][0]["status"] = "addressed"
    curr_stale["status_changes"] = [
        {
            "objection_id": "OBJ-1",
            "from_status": "open",
            "to_status": "addressed",
            "reason": "Old historical note.",
            "changed_at": "2020-01-01T00:00:00Z",
        }
    ]
    assert pv.validate_record(curr_stale, previous=prev)["ok"] is False

    # C. Valid multi-hop chain open->deferred->addressed passes both for retained and dropped (S1-4)
    curr_chain = _next_rev(prev)
    curr_chain["claims"][0]["counter"][0]["status"] = "addressed"
    curr_chain["status_changes"] = [
        {
            "objection_id": "OBJ-1",
            "from_status": "open",
            "to_status": "deferred",
            "reason": "Deferred pending bench.",
            "changed_at": "2026-12-18T21:05:00Z",
        },
        {
            "objection_id": "OBJ-1",
            "from_status": "deferred",
            "to_status": "addressed",
            "reason": "Bench closed the concern.",
            "changed_at": "2026-12-18T21:10:00Z",
        },
    ]
    assert pv.validate_record(curr_chain, previous=prev)["ok"] is True

    curr_drop_chain = copy.deepcopy(curr_chain)
    curr_drop_chain["claims"][0]["counter"] = [{"id": "OBJ-2", "summary": "New open risk."}]
    assert pv.validate_record(curr_drop_chain, previous=prev)["ok"] is True

    # D. Record id mismatch, non-advancing as_of, mutated summary/author, and unknown status_change id fail (S1-10)
    curr_mut = _next_rev(prev, as_of="2026-12-18T21:00:00Z")
    curr_mut["id"] = "different-record"
    curr_mut["claims"][0]["counter"][0]["summary"] = "Quietly rewritten summary."
    curr_mut["claims"][0]["counter"][0]["author"] = "someone-else"
    curr_mut["status_changes"] = [
        {
            "objection_id": "OBJ-GHOST",
            "from_status": "open",
            "to_status": "withdrawn",
            "reason": "Ghost objection.",
            "changed_at": "2026-12-18T21:00:00Z",
        }
    ]
    errs = pv.validate_record(curr_mut, previous=prev)["errors"]
    assert any("record id mismatch" in e for e in errs)
    assert any("strictly advance" in e for e in errs)
    assert any("summary mutated" in e for e in errs)
    assert any("author mutated" in e for e in errs)
    assert any("OBJ-GHOST" in e for e in errs)


def test_distinct_evidence_origins_rejects_conflicting_origin_ids_and_merges_same_hash(tmp_path: Path):
    # S1-7: conflicting origin_id on identical sha256 fails; mixed explicit+implicit collapses to 1.
    content = "line1\nline2\nline3\nline4\n"
    _, sha1 = _write_source(tmp_path, "notes/doc1.md", content)
    _, sha2 = _write_source(tmp_path, "notes/doc2.md", content)
    assert sha1 == sha2

    rec_conflict = _base_record(sha1, sha2)
    rec_conflict["sources"][0]["origin_id"] = "origin-a"
    rec_conflict["sources"][1]["origin_id"] = "origin-b"
    rec_conflict["claims"][0]["supports"] = ["src-doc-1@L1-L2", "src-doc-2@L1-L2"]
    r_conf = pv.validate_record(rec_conflict, sources_root=tmp_path)
    assert r_conf["ok"] is False
    assert any("conflicting origin_id" in e for e in r_conf["errors"])

    # One explicit origin_id + one omitted origin_id sharing identical sha256 = 1 origin
    rec_merge = _base_record(sha1, sha2)
    rec_merge["sources"][0]["origin_id"] = "origin-a"
    rec_merge["claims"][0]["supports"] = ["src-doc-1@L1-L2", "src-doc-2@L1-L2"]
    rec_merge["claims"][0]["reviewers"] = ["reviewer-c"]
    r_ok = pv.validate_record(rec_merge, sources_root=tmp_path)
    assert r_ok["ok"] is True, r_ok["errors"]
    assert r_ok["accounting"]["distinct_evidence_origins"] == 1
    assert r_ok["accounting"]["distinct_reviewers"] == 3


def test_positions_reject_consensus_and_merged_fields(tmp_path: Path):
    _, sha = _write_source(tmp_path, "notes/doc1.md", "1\n2\n3\n4\n")
    rec = _base_record(sha)
    rec["consensus"] = "everyone agrees"
    rec["positions"][0]["merged"] = True
    errs = pv.validate_record(rec)["errors"]
    assert any("root.consensus" in e for e in errs)
    assert any("positions[0].merged" in e for e in errs)


def test_strict_json_and_cli_readonly(tmp_path: Path):
    dup = tmp_path / "dup.json"
    dup.write_text('{"a": 1, "a": 2}\n', encoding="utf-8")
    with pytest.raises(pv.StrictJSONError, match="duplicate"):
        pv.load_strict_json(dup)

    nan = tmp_path / "nan.json"
    nan.write_text('{"x": NaN}\n', encoding="utf-8")
    with pytest.raises(pv.StrictJSONError, match="non-finite"):
        pv.load_strict_json(nan)

    src_file, sha = _write_source(tmp_path, "notes/doc1.md", "1\n2\n3\n4\n")
    rec_path = tmp_path / "record.json"
    rec_path.write_text(json.dumps(_base_record(sha), indent=2), encoding="utf-8")
    before_bytes = rec_path.read_bytes()
    before_src = src_file.read_bytes()

    proc = subprocess.run(
        [sys.executable, str(SCRIPT), str(rec_path), "--sources-root", str(tmp_path), "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    out = json.loads(proc.stdout)
    assert out["ok"] is True
    assert out["sources_verified"] is True
    assert rec_path.read_bytes() == before_bytes
    assert src_file.read_bytes() == before_src


def test_unreferenced_source_and_inverted_pointers_rejected(tmp_path: Path):
    _, sha = _write_source(tmp_path, "notes/doc1.md", "1\n2\n3\n4\n")
    _write_source(tmp_path, "notes/doc2.md", "other\n")
    rec = _base_record(sha, "f" * 64)
    assert any("sources[src-doc-2]: sha256 mismatch" in e for e in pv.validate_record(rec, sources_root=tmp_path)["errors"])

    for bad_ptr in ("src-doc-1@L4-L2", "src-doc-1@L0", "src-doc-1@0-2"):
        rec_p = _base_record(sha)
        rec_p["claims"][0]["supports"] = [bad_ptr]
        assert any("invalid pointer" in e for e in pv.validate_record(rec_p, sources_root=tmp_path)["errors"])


def test_multirevision_history_settled_removal_new_objection_and_claim_moves(tmp_path: Path):
    # N-1, N-2, N-3, N-6: 3-revision chains preserve status_changes history, allow removing
    # already-terminal objections, reject contradictory new-objection changes, and block
    # moving objections across claims or mutating claim statements.
    _, sha = _write_source(tmp_path, "notes/doc1.md", "1\n2\n3\n4\n")
    v1 = _base_record(sha)

    # N-1: v1 -> v2 closes and removes OBJ-1; v3 preserves v2's status_changes history
    v2 = _next_rev(v1, as_of="2026-12-18T21:15:00Z")
    v2["claims"][0]["counter"] = [{"id": "OBJ-2", "summary": "New open risk."}]
    v2["status_changes"] = [
        {
            "objection_id": "OBJ-1",
            "from_status": "open",
            "to_status": "addressed",
            "reason": "Fixed in synthetic rev 2.",
            "changed_at": "2026-12-18T21:10:00Z",
        }
    ]
    assert pv.validate_record(v2, previous=v1)["ok"] is True

    v3 = _next_rev(v2, as_of="2026-12-18T21:30:00Z")
    assert pv.validate_record(v3, previous=v2)["ok"] is True

    # Erasing v2's status_changes entry in v3 must fail (append-only audit history)
    v3_erased = copy.deepcopy(v3)
    v3_erased["status_changes"] = []
    assert any("erased or modified" in e for e in pv.validate_record(v3_erased, previous=v2)["errors"])

    # N-3: v2 retains OBJ-1 in terminal 'addressed' status; v3 removes OBJ-1 cleanly
    v2_keep = _next_rev(v1, as_of="2026-12-18T21:15:00Z")
    v2_keep["claims"][0]["counter"][0]["status"] = "addressed"
    v2_keep["claims"][0]["counter"].append({"id": "OBJ-2", "summary": "Second open risk."})
    v2_keep["status_changes"] = copy.deepcopy(v2["status_changes"])
    assert pv.validate_record(v2_keep, previous=v1)["ok"] is True

    v3_drop_settled = _next_rev(v2_keep, as_of="2026-12-18T21:30:00Z")
    v3_drop_settled["claims"][0]["counter"] = [{"id": "OBJ-2", "summary": "Second open risk."}]
    assert pv.validate_record(v3_drop_settled, previous=v2_keep)["ok"] is True

    # N-2: contradictory status_changes on a brand-new objection fails with --previous
    v2_bad_new = _next_rev(v1, as_of="2026-12-18T21:15:00Z")
    v2_bad_new["claims"][0]["counter"].append(
        {"id": "OBJ-NEW", "summary": "Fresh objection.", "status": "open"}
    )
    v2_bad_new["status_changes"] = [
        {
            "objection_id": "OBJ-NEW",
            "from_status": "open",
            "to_status": "refuted",
            "reason": "Contradicts open status.",
            "changed_at": "2026-12-18T21:10:00Z",
        }
    ]
    assert any("OBJ-NEW" in e and "contradicting" in e for e in pv.validate_record(v2_bad_new, previous=v1)["errors"])

    # N-6: moving OBJ-1 to another claim or rewriting CLM-1's statement fails
    v2_move = _next_rev(v1, as_of="2026-12-18T21:15:00Z")
    moved_obj = copy.deepcopy(v2_move["claims"][0]["counter"][0])
    v2_move["claims"][0]["statement"] = "Quietly rewritten claim statement."
    v2_move["claims"][0]["counter"] = [{"id": "OBJ-ALT", "summary": "Filler objection."}]
    v2_move["claims"].append(
        {
            "id": "CLM-2",
            "statement": "Trivial side claim.",
            "kind": "fact",
            "supports": ["src-doc-1@L1"],
            "evidence_kind": "direct_observation",
            "confidence": "low",
            "counter": [moved_obj],
            "limits": ["Synthetic test claim."],
        }
    )
    errs_move = pv.validate_record(v2_move, previous=v1)["errors"]
    assert any("CLM-1" in e and "statement mutated" in e for e in errs_move)
    assert any("OBJ-1" in e and "moved from claim 'CLM-1' to 'CLM-2'" in e for e in errs_move)


def test_transitive_evidence_origin_bridge_deduplicates_uncited_link(tmp_path: Path):
    # N-4: A(hash1, origin X) bridges B(hash1, no origin) and C(hash2, origin X)
    # even when only B and C are cited.
    _, sha1 = _write_source(tmp_path, "notes/a.md", "same content\nline 2\nline 3\nline 4\n")
    _, sha1_b = _write_source(tmp_path, "notes/b.md", "same content\nline 2\nline 3\nline 4\n")
    _, sha2 = _write_source(tmp_path, "notes/c.md", "reformatted copy\nline 2\nline 3\nline 4\n")
    assert sha1 == sha1_b and sha1 != sha2

    rec = _base_record(sha1)
    rec["sources"] = [
        {"id": "src-a", "uri": "notes/a.md", "version": "v1", "sha256": sha1, "origin_id": "study-x", "assessment": "Bridge A."},
        {"id": "src-b", "uri": "notes/b.md", "version": "v1", "sha256": sha1_b, "assessment": "Copy B."},
        {"id": "src-c", "uri": "notes/c.md", "version": "v1", "sha256": sha2, "origin_id": "study-x", "assessment": "Copy C."},
    ]
    rec["claims"][0]["supports"] = ["src-b@L1-L2", "src-c@L1-L2"]
    rec["claims"][0]["counter"][0]["source_ref"] = "src-b@L4"
    report = pv.validate_record(rec, sources_root=tmp_path)
    assert report["ok"] is True, report["errors"]
    assert report["accounting"]["referenced_source_count"] == 2
    assert report["accounting"]["distinct_evidence_origins"] == 1
