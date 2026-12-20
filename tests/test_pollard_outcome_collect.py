"""Offline unit, adversarial, contract, closed-loop E2E, and hygiene tests for
scripts/pollard_outcome_collect.py implementing docs/spec/contracts/pollard-skaffen-feedback-0.1.md.
"""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
COLLECT_CLI = ROOT / "scripts" / "pollard_outcome_collect.py"
RECORD_CLI = ROOT / "scripts" / "pollard_record.py"
VALIDATOR_CLI = ROOT / "scripts" / "pollard_validate.py"
FEEDBACK_SPEC = ROOT / "docs" / "spec" / "contracts" / "pollard-skaffen-feedback-0.1.md"

EXPECTED_SPEC_S7_SHA256 = (
    "166ef0e4e5079ac4b55ab9d9124d25c392b6dc00b2fa0e6aceb51b960d658e00"
)

# Fragment-assembled patterns so this test file never triggers hygiene or secret scanners.
_PRIVATE_HOSTS = "|".join(["zk" + "lw", "clavain" + r"\.local", "getbb" + r"\.app"])
HYGIENE_PATTERNS = {
    "home path": re.compile(
        r"(?:/(?:ho" + r"me|Us" + r"ers)/[A-Za-z0-9._-]+/|(?:^|[^A-Za-z0-9._-])/ro" + r"ot/)"
    ),
    "private host": re.compile(rf"\b(?:{_PRIVATE_HOSTS})\b", re.IGNORECASE),
    "aws key": re.compile(r"AK" + r"IA[A-Z0-9]{16}"),
    "slack token": re.compile(r"xo" + r"x[abprs]-[A-Za-z0-9-]{10,}"),
    "stripe key": re.compile(r"sk_(?:li" + r"ve|te" + r"st)_[A-Za-z0-9_-]{16,}"),
    "google key": re.compile(r"AI" + r"za[A-Za-z0-9_-]{35}"),
    "private key pem": re.compile(r"-----BEGIN [A-Z ]*PRI" + r"VATE KEY-----"),
}


def _load_collector_module():
    spec = importlib.util.spec_from_file_location("pollard_outcome_collect_mod", COLLECT_CLI)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run_collect(*args: str, timeout: float = 30) -> tuple[int, dict, str]:
    proc = subprocess.run(
        [sys.executable, str(COLLECT_CLI), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )
    assert "Traceback (most recent call last)" not in proc.stderr, proc.stderr
    assert "Traceback (most recent call last)" not in proc.stdout, proc.stdout
    payload = json.loads(proc.stdout)
    return proc.returncode, payload, proc.stderr


def _run_record(*args: str, timeout: float = 30) -> tuple[int, dict]:
    proc = subprocess.run(
        [sys.executable, str(RECORD_CLI), *args, "--json"],
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )
    return proc.returncode, json.loads(proc.stdout)


def _run_validate(*args: str, timeout: float = 30) -> tuple[int, dict]:
    proc = subprocess.run(
        [sys.executable, str(VALIDATOR_CLI), *args, "--json"],
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )
    return proc.returncode, json.loads(proc.stdout)


def _extract_spec_s7_example() -> dict:
    text = FEEDBACK_SPEC.read_text(encoding="utf-8")
    m = re.search(r"```json\n(.*?)\n```", text, re.DOTALL)
    assert m is not None, "Section 7 JSON example block missing in feedback spec"
    return json.loads(m.group(1))


def _make_adopted_pollard_record(
    base_dir: Path,
    *,
    record_id: str = "POLL-COLLECT-1",
    visibility: str = "internal",
    adoption_status: str | None = "adopted",
    with_outcome: bool = False,
) -> tuple[Path, Path]:
    """Build a valid pollard/0.2 record via pollard_record.py init -> decision -> adoption."""
    src_dir = base_dir / "sources"
    src_dir.mkdir(parents=True, exist_ok=True)
    doc = src_dir / "evidence.md"
    doc.write_text("line 1\nline 2\nline 3\nline 4\n", encoding="utf-8")

    case_dir = base_dir / "record_case"
    rc, payload = _run_record(
        "init",
        "--out-dir",
        str(case_dir),
        "--id",
        record_id,
        "--owner",
        "pollard-lead",
        "--visibility",
        visibility,
        "--as-of",
        "2026-12-01T00:00:00Z",
        "--question",
        "Does the proposed guard reduce post-merge P1 escapes?",
        "--sources-root",
        str(src_dir),
        "--source-file",
        "evidence.md#L1-L3",
    )
    assert rc == 0 and payload["ok"], payload
    rec_path = case_dir / "record.json"

    rc, payload = _run_record(
        "record-decision",
        str(rec_path),
        "--in-place",
        "--as-of",
        "2026-12-02T00:00:00Z",
        "--receipt-id",
        "DEC-1",
        "--status",
        "approved",
        "--authority",
        "ops-steward",
        "--sources-root",
        str(src_dir),
        "--brief-root",
        str(case_dir),
    )
    assert rc == 0 and payload["ok"], payload

    if adoption_status is not None:
        rc, payload = _run_record(
            "record-adoption",
            str(rec_path),
            "--in-place",
            "--as-of",
            "2026-12-05T00:00:00Z",
            "--observed-at",
            "2026-12-05T00:00:00Z",
            "--status",
            adoption_status,
            "--receipt-id",
            "ADOPT-1",
            "--evidence-ref",
            "pr:example/repo#42",
            "--sources-root",
            str(src_dir),
            "--brief-root",
            str(case_dir),
        )
        assert rc == 0 and payload["ok"], payload

    if with_outcome:
        rc, payload = _run_record(
            "record-outcome",
            str(rec_path),
            "--in-place",
            "--as-of",
            "2026-12-14T00:00:00Z",
            "--observed-at",
            "2026-12-14T00:00:00Z",
            "--status",
            "inconclusive",
            "--receipt-id",
            "OUT-PRIOR-1",
            "--evidence-ref",
            "alephspect:ALSP-PRIOR-1",
            "--sources-root",
            str(src_dir),
            "--brief-root",
            str(case_dir),
        )
        assert rc == 0 and payload["ok"], payload

    return rec_path, src_dir


def _build_shadow_rows(
    *,
    start_dt: datetime,
    count: int,
    step_hours: float,
    positive_count: int,
    missing_count: int = 0,
    style: str = "b5_line",
) -> list[dict]:
    rows: list[dict] = []
    labeled_count = count - missing_count
    for i in range(count):
        ts = (start_dt + timedelta(hours=i * step_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        if i >= labeled_count:
            if style == "verification":
                rows.append(
                    {
                        "name": "b5-shadow",
                        "state": "UNVERIFIABLE",
                        "evidence": "[B5-shadow] telemetry dropped",
                        "decision_type": "skipped",
                        "timestamp_ms": int(
                            (start_dt + timedelta(hours=i * step_hours)).timestamp() * 1000
                        ),
                    }
                )
            else:
                rows.append({"ts": ts, "status": "missing", "complexity": "C1"})
            continue

        is_pos = i < positive_count
        if style == "b5_line":
            if is_pos:
                line = "[B5-shadow] unavailable: interfer not responding (would route sonnet \u2192 local:qwen)"
            else:
                line = "[B5-shadow] would route locally: sonnet \u2192 local:qwen (complexity=C1 phase=review agent=fd-style)"
            rows.append({"ts": ts, "line": line})
        elif style == "executor_shadow":
            rows.append(
                {
                    "ts": ts,
                    "class": "default",
                    "mode": "shadow",
                    "would_route": ["local-openai"] if is_pos else [],
                    "chosen": "claude-sonnet",
                    "prompt_file": "/tmp/synthetic-prompt.txt",
                    "cwd": "/workspace/synthetic-repo",
                }
            )
        elif style == "verification":
            rows.append(
                {
                    "name": "b5-shadow",
                    "state": "VERIFIED",
                    "evidence": (
                        "[B5-shadow] unavailable: interfer not responding"
                        if is_pos
                        else "[B5-shadow] would route locally: sonnet \u2192 local:qwen (complexity=C1)"
                    ),
                    "decision_type": "endpoint-unreachable" if is_pos else "would_route",
                    "timestamp_ms": int(
                        (start_dt + timedelta(hours=i * step_hours)).timestamp() * 1000
                    ),
                }
            )
        elif style == "structured":
            rows.append(
                {
                    "ts": ts,
                    "event": "unavailable" if is_pos else "would_route_locally",
                    "available": not is_pos,
                    "eligible": True,
                    "complexity": "C1",
                    "agent": "fd-style",
                }
            )
    return rows


# ---------------------------------------------------------------------------
# 1. Section 7 Canonical Digest & Feedback Summary Verification
# ---------------------------------------------------------------------------


def test_compute_payload_sha256_matches_spec_section_7_verbatim(tmp_path: Path):
    mod = _load_collector_module()
    example = _extract_spec_s7_example()

    computed = mod.compute_payload_sha256(example)
    assert computed == EXPECTED_SPEC_S7_SHA256
    assert computed == example["payload_sha256"]

    ok, errs, bv = mod.validate_feedback_summary(example)
    assert ok is True and errs == [] and bv is False

    # CLI verification via both feedback-summary and metrics-json auto-detection
    ex_file = tmp_path / "spec_s7.json"
    ex_file.write_text(json.dumps(example, indent=2) + "\n", encoding="utf-8")

    for kind in ("feedback-summary", "metrics-json"):
        rc, payload, _ = _run_collect("--source-kind", kind, "--input", str(ex_file))
        assert rc == 0 and payload["ok"] is True and payload["rejected"] is False
        assert payload["payload_sha256"] == EXPECTED_SPEC_S7_SHA256
        assert payload["evidence_ref"] == "alephspect:ALSP-2026W51-CODE-REVIEW-01"
        assert payload["outcome"]["status"] == "helped"
        assert payload["classification"]["sufficient"] is True
        assert payload["classification"]["window_days"] == 7.0
        assert abs(payload["classification"]["delta"] - (-0.05)) <= 1e-12


def test_feedback_summary_tampered_payload_sha256_hard_rejected(tmp_path: Path):
    example = _extract_spec_s7_example()
    example["cohort_size"] = 43  # tamper without updating payload_sha256
    bad_file = tmp_path / "tampered.json"
    bad_file.write_text(json.dumps(example), encoding="utf-8")
    out_sum = tmp_path / "should_not_exist" / "summary.json"

    rc, payload, _ = _run_collect(
        "--source-kind",
        "feedback-summary",
        "--input",
        str(bad_file),
        "--out-summary",
        str(out_sum),
    )
    assert rc == 1
    assert payload["ok"] is False and payload["rejected"] is True
    assert any("digest mismatch" in e for e in payload["errors"])
    assert not out_sum.exists()
    assert not out_sum.parent.exists()


# ---------------------------------------------------------------------------
# 2. Adapter: metrics-json (counts & pre-computed rates + polarity matrix)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("polarity", "b_rate", "o_rate", "min_effect", "expected_status"),
    [
        ("lower_is_better", 0.20, 0.10, 0.01, "helped"),
        ("lower_is_better", 0.20, 0.205, 0.01, "neutral"),
        ("lower_is_better", 0.20, 0.195, 0.01, "neutral"),
        ("lower_is_better", 0.20, 0.30, 0.01, "regressed"),
        ("higher_is_better", 0.60, 0.75, 0.01, "helped"),
        ("higher_is_better", 0.60, 0.605, 0.01, "neutral"),
        ("higher_is_better", 0.60, 0.45, 0.01, "regressed"),
        ("lower_is_better", 0.20, 0.17, 0.05, "neutral"),
        ("lower_is_better", 0.20, 0.14, 0.05, "helped"),
    ],
)
def test_metrics_json_precomputed_rates_polarity_matrix(
    tmp_path: Path,
    polarity: str,
    b_rate: float,
    o_rate: float,
    min_effect: float,
    expected_status: str,
):
    snap = {
        "summary_id": "SNAP-RATES-01",
        "metric_name": "post_merge_p1_escape_rate" if polarity == "lower_is_better" else "defect_detection_recall",
        "polarity": polarity,
        "baseline_rate": b_rate,
        "observed_rate": o_rate,
        "sample_size": 30,
        "coverage_rate": 1.0,
        "window_days": 14,
        "observed_at": "2026-12-19T00:00:00Z",
    }
    inp = tmp_path / "rates.json"
    inp.write_text(json.dumps(snap), encoding="utf-8")

    rc, payload, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(inp),
        "--min-effect",
        str(min_effect),
    )
    assert rc == 0 and payload["ok"] is True
    assert payload["outcome"]["status"] == expected_status
    assert payload["evidence_ref"] == "alephspect:SNAP-RATES-01"
    ded = payload["summary"]["defect_escape_delta"]
    assert abs(ded["delta"] - (o_rate - b_rate)) <= 1e-9


def test_metrics_json_counts_mode_and_digest_roundtrip(tmp_path: Path):
    mod = _load_collector_module()
    snap = {
        "summary_id": "SNAP-COUNTS-01",
        "metric_name": "revert_rate",
        "polarity": "lower_is_better",
        "baseline_count": 12,
        "baseline_events": 100,
        "observed_count": 4,
        "observed_events": 80,
        "missing_count": 4,
        "window_days": 10,
        "observed_at": "2026-12-19T12:00:00Z",
        "model_family": "claude-sonnet",
        "task_class": "bugfix",
        "selection_bias_notes": "Includes all merged PRs in synthetic cohort; 4 timed-out CI runs marked missing.",
    }
    inp = tmp_path / "counts.json"
    inp.write_text(json.dumps(snap), encoding="utf-8")
    out_sum = tmp_path / "out" / "summary.json"

    rc, payload, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(inp),
        "--out-summary",
        str(out_sum),
    )
    assert rc == 0 and payload["ok"] is True
    assert payload["outcome"]["status"] == "helped"
    assert payload["summary"]["cohort_size"] == 84
    assert abs(payload["summary"]["coverage_rate"] - (80 / 84)) <= 1e-9
    assert abs(payload["summary"]["missing_data_rate"] - (4 / 84)) <= 1e-9
    assert abs(payload["summary"]["defect_escape_delta"]["delta"] - (0.05 - 0.12)) <= 1e-9
    assert out_sum.is_file()

    written = json.loads(out_sum.read_text(encoding="utf-8"))
    assert written["payload_sha256"] == mod.compute_payload_sha256(written)

    # Re-ingesting the written summary via feedback-summary must validate cleanly!
    rc2, payload2, _ = _run_collect("--source-kind", "feedback-summary", "--input", str(out_sum))
    assert rc2 == 0 and payload2["ok"] is True
    assert payload2["payload_sha256"] == written["payload_sha256"]


# ---------------------------------------------------------------------------
# 3. Adapter: shadow-jsonl (Clavain B5 lines, executor shadow, verification)
# ---------------------------------------------------------------------------


def test_shadow_jsonl_split_at_clavain_b5_lines_helped(tmp_path: Path):
    base_rows = _build_shadow_rows(
        start_dt=datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc),
        count=20,
        step_hours=12,
        positive_count=8,  # 40% unavailable in baseline
        style="b5_line",
    )
    obs_rows = _build_shadow_rows(
        start_dt=datetime(2026, 12, 5, 0, 0, tzinfo=timezone.utc),
        count=20,
        step_hours=12,  # spans 9.5 days
        positive_count=1,  # 5% unavailable in observed
        style="b5_line",
    )
    log_path = tmp_path / "b5-shadow.jsonl"
    log_path.write_text(
        "\n".join(json.dumps(r) for r in (base_rows + obs_rows)) + "\n",
        encoding="utf-8",
    )

    rc, payload, _ = _run_collect(
        "--source-kind",
        "shadow-jsonl",
        "--input",
        str(log_path),
        "--split-at",
        "2026-12-05T00:00:00Z",
        "--summary-id",
        "ALSP-B5-SHADOW-01",
        "--metric-name",
        "b5_unavailable_rate",
    )
    assert rc == 0 and payload["ok"] is True
    assert payload["outcome"]["status"] == "helped"
    assert payload["summary"]["defect_escape_delta"]["polarity"] == "lower_is_better"
    assert abs(payload["summary"]["defect_escape_delta"]["baseline_rate"] - 0.40) <= 1e-9
    assert abs(payload["summary"]["defect_escape_delta"]["observed_rate"] - 0.05) <= 1e-9
    assert abs(payload["summary"]["defect_escape_delta"]["delta"] - (-0.35)) <= 1e-9

    # Same log evaluated on complement metric b5_availability_rate (higher_is_better) -> also helped (+0.35)
    rc2, payload2, _ = _run_collect(
        "--source-kind",
        "shadow-jsonl",
        "--input",
        str(log_path),
        "--split-at",
        "2026-12-05T00:00:00Z",
        "--summary-id",
        "ALSP-B5-AVAIL-01",
        "--metric-name",
        "b5_availability_rate",
    )
    assert rc2 == 0 and payload2["outcome"]["status"] == "helped"
    assert payload2["summary"]["defect_escape_delta"]["polarity"] == "higher_is_better"
    assert abs(payload2["summary"]["defect_escape_delta"]["delta"] - 0.35) <= 1e-9


def test_shadow_jsonl_two_file_executor_shadow_and_verification_missingness(tmp_path: Path):
    base_rows = _build_shadow_rows(
        start_dt=datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc),
        count=15,
        step_hours=12,
        positive_count=3,  # 20% would_route
        style="executor_shadow",
    )
    obs_rows = _build_shadow_rows(
        start_dt=datetime(2026, 12, 5, 0, 0, tzinfo=timezone.utc),
        count=20,
        step_hours=12,
        positive_count=12,  # 60% would_route
        style="executor_shadow",
    )
    b_path = tmp_path / "base.jsonl"
    o_path = tmp_path / "obs.jsonl"
    b_path.write_text("\n".join(json.dumps(r) for r in base_rows) + "\n", encoding="utf-8")
    o_path.write_text("\n".join(json.dumps(r) for r in obs_rows) + "\n", encoding="utf-8")

    rc, payload, _ = _run_collect(
        "--source-kind",
        "shadow-jsonl",
        "--baseline-input",
        str(b_path),
        "--observed-input",
        str(o_path),
        "--summary-id",
        "ALSP-EXEC-SHADOW-01",
        "--metric-name",
        "b5_would_route_rate",
    )
    assert rc == 0 and payload["outcome"]["status"] == "helped"
    assert abs(payload["summary"]["defect_escape_delta"]["delta"] - 0.40) <= 1e-9
    # Ensure cwd/prompt_file never leaked into the emitted summary
    summary_text = json.dumps(payload["summary"])
    assert "synthetic-prompt" not in summary_text
    assert "/workspace/" not in summary_text

    # Verification-style JSONL with 30% UNVERIFIABLE rows -> trips §5.2 missing_data_rate > 0.20 -> inconclusive
    v_base = _build_shadow_rows(
        start_dt=datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc),
        count=12,
        step_hours=12,
        positive_count=6,
        style="verification",
    )
    v_obs = _build_shadow_rows(
        start_dt=datetime(2026, 12, 5, 0, 0, tzinfo=timezone.utc),
        count=20,
        step_hours=12,
        positive_count=0,
        missing_count=6,  # 30% missing
        style="verification",
    )
    v_log = tmp_path / "microrouter-shadow.jsonl"
    v_log.write_text("\n".join(json.dumps(r) for r in (v_base + v_obs)) + "\n", encoding="utf-8")
    rc_v, payload_v, _ = _run_collect(
        "--source-kind",
        "shadow-jsonl",
        "--input",
        str(v_log),
        "--split-at",
        "2026-12-05T00:00:00Z",
        "--summary-id",
        "ALSP-MICROROUTER-01",
        "--metric-name",
        "b5_unavailable_rate",
    )
    assert rc_v == 0 and payload_v["ok"] is True
    assert payload_v["outcome"]["status"] == "inconclusive"
    assert payload_v["classification"]["sufficient"] is False
    assert any("missing_data_rate" in r for r in payload_v["classification"]["sufficiency_reasons"])


def test_shadow_jsonl_zero_observed_rows_classifies_inconclusive(tmp_path: Path):
    base_rows = _build_shadow_rows(
        start_dt=datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc),
        count=12,
        step_hours=12,
        positive_count=4,
        style="structured",
    )
    log_path = tmp_path / "zero-obs.jsonl"
    log_path.write_text("\n".join(json.dumps(r) for r in base_rows) + "\n", encoding="utf-8")
    rc, payload, _ = _run_collect(
        "--source-kind",
        "shadow-jsonl",
        "--input",
        str(log_path),
        "--split-at",
        "2026-12-05T00:00:00Z",
        "--window-end",
        "2026-12-19T00:00:00Z",
        "--summary-id",
        "ALSP-ZERO-OBS-01",
        "--metric-name",
        "b5_unavailable_rate",
    )
    assert rc == 0 and payload["ok"] is True
    assert payload["summary"]["cohort_size"] == 0
    assert payload["outcome"]["status"] == "inconclusive"


# ---------------------------------------------------------------------------
# 4. Adapter: sqlite-events (immutable RO, zero WAL/SHM, zero SQL injection)
# ---------------------------------------------------------------------------


def _create_events_db(db_path: Path, rows: list[tuple], *, wal: bool = False) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        if wal:
            conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute(
            "CREATE TABLE telemetry_events ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "event_ts TEXT, "
            "defect_escaped INTEGER, "
            "component TEXT)"
        )
        conn.executemany(
            "INSERT INTO telemetry_events (event_ts, defect_escaped, component) VALUES (?, ?, ?)",
            rows,
        )
        conn.commit()
    finally:
        conn.close()
    # Ensure clean base file with no residual sidecar files before read-only check.
    for sfx in ("-wal", "-shm"):
        sidecar = Path(str(db_path) + sfx)
        if sidecar.exists():
            sidecar.unlink()


def test_sqlite_events_immutable_ro_zero_wal_shm_in_readonly_dir(tmp_path: Path):
    ro_dir = tmp_path / "ro db dir"
    ro_dir.mkdir()
    db_path = ro_dir / "alephspect ?#.sqlite"

    rows: list[tuple] = []
    b_start = datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc)
    for i in range(20):
        ts = (b_start + timedelta(hours=12 * i)).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows.append((ts, 1 if i < 6 else 0, "interflux"))  # 30% defect rate
    o_start = datetime(2026, 12, 5, 0, 0, tzinfo=timezone.utc)
    for i in range(25):
        ts = (o_start + timedelta(hours=12 * i)).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows.append((ts, 1 if i < 2 else 0, "interflux"))  # 8% defect rate
    # Distractor row from another component filtered out via parameterized WHERE
    rows.append(("2026-12-10T00:00:00Z", 1, "other-svc"))

    _create_events_db(db_path, rows, wal=True)
    mtime_before = db_path.stat().st_mtime_ns
    files_before = sorted(os.listdir(ro_dir))

    os.chmod(db_path, 0o444)
    os.chmod(ro_dir, 0o555)
    try:
        rc, payload, _ = _run_collect(
            "--source-kind",
            "sqlite-events",
            "--input",
            str(db_path),
            "--table",
            "telemetry_events",
            "--timestamp-col",
            "event_ts",
            "--outcome-col",
            "defect_escaped",
            "--filter-col",
            "component",
            "--filter-value",
            "interflux",
            "--split-at",
            "2026-12-05T00:00:00Z",
            "--summary-id",
            "ALSP-SQLITE-01",
            "--metric-name",
            "post_merge_p1_escape_rate",
            "--polarity",
            "lower_is_better",
        )
        assert rc == 0 and payload["ok"] is True
        assert payload["outcome"]["status"] == "helped"
        assert payload["counts"]["baseline_labeled"] == 20
        assert payload["counts"]["observed_labeled"] == 25
        assert abs(payload["summary"]["defect_escape_delta"]["baseline_rate"] - 0.30) <= 1e-9
        assert abs(payload["summary"]["defect_escape_delta"]["observed_rate"] - 0.08) <= 1e-9
        assert sorted(os.listdir(ro_dir)) == files_before
        assert db_path.stat().st_mtime_ns == mtime_before
    finally:
        os.chmod(ro_dir, 0o755)
        os.chmod(db_path, 0o644)


@pytest.mark.parametrize(
    ("flag", "bad_ident"),
    [
        ("--table", "telemetry_events; DROP TABLE telemetry_events; --"),
        ("--table", "telemetry_events UNION SELECT 1,2"),
        ("--table", "1invalid_leading_digit"),
        ("--table", "raw_trajectory"),
        ("--timestamp-col", "event_ts\" OR 1=1 --"),
        ("--outcome-col", "raw_prompts"),
        ("--outcome-col", "defect_escaped; ATTACH DATABASE '/tmp/x' AS x"),
        ("--filter-col", "component -- comment"),
    ],
)
def test_sqlite_events_rejects_sql_injection_and_raw_columns(
    tmp_path: Path, flag: str, bad_ident: str
):
    db_path = tmp_path / "events.sqlite"
    _create_events_db(db_path, [("2026-12-10T00:00:00Z", 0, "interflux")])

    args = [
        "--source-kind",
        "sqlite-events",
        "--input",
        str(db_path),
        "--table",
        "telemetry_events",
        "--timestamp-col",
        "event_ts",
        "--outcome-col",
        "defect_escaped",
        "--split-at",
        "2026-12-12T00:00:00Z",
        "--summary-id",
        "ALSP-SQLI-01",
        "--metric-name",
        "escape_rate",
        "--polarity",
        "lower_is_better",
    ]
    if flag == "--filter-col":
        args.extend(["--filter-col", bad_ident, "--filter-value", "interflux"])
    else:
        idx = args.index(flag)
        args[idx + 1] = bad_ident

    rc, payload, _ = _run_collect(*args)
    assert rc == 1
    assert payload["ok"] is False and payload["rejected"] is True


def test_sqlite_events_rejects_views_corrupt_files_and_missing_db_without_creating_file(
    tmp_path: Path,
):
    # 1. Missing DB must be rejected and MUST NOT create an empty DB file.
    missing_db = tmp_path / "does-not-exist.sqlite"
    rc, payload, _ = _run_collect(
        "--source-kind",
        "sqlite-events",
        "--input",
        str(missing_db),
        "--split-at",
        "2026-12-12T00:00:00Z",
        "--summary-id",
        "ALSP-MISS-DB",
        "--metric-name",
        "escape_rate",
        "--polarity",
        "lower_is_better",
    )
    assert rc == 1 and payload["rejected"] is True
    assert not missing_db.exists()

    # 2. Corrupt non-SQLite file
    corrupt = tmp_path / "corrupt.sqlite"
    corrupt.write_bytes(b"NOT A SQLITE DATABASE FILE AT ALL")
    rc2, payload2, _ = _run_collect(
        "--source-kind",
        "sqlite-events",
        "--input",
        str(corrupt),
        "--split-at",
        "2026-12-12T00:00:00Z",
        "--summary-id",
        "ALSP-CORRUPT-DB",
        "--metric-name",
        "escape_rate",
        "--polarity",
        "lower_is_better",
    )
    assert rc2 == 1 and payload2["rejected"] is True

    # 3. SQLite VIEW rejected (base tables only)
    view_db = tmp_path / "view.sqlite"
    _create_events_db(view_db, [("2026-12-10T00:00:00Z", 0, "interflux")])
    c = sqlite3.connect(str(view_db))
    c.execute("CREATE VIEW events_view AS SELECT event_ts, defect_escaped FROM telemetry_events;")
    c.commit()
    c.close()
    rc3, payload3, _ = _run_collect(
        "--source-kind",
        "sqlite-events",
        "--input",
        str(view_db),
        "--table",
        "events_view",
        "--timestamp-col",
        "event_ts",
        "--outcome-col",
        "defect_escaped",
        "--split-at",
        "2026-12-12T00:00:00Z",
        "--summary-id",
        "ALSP-VIEW-DB",
        "--metric-name",
        "escape_rate",
        "--polarity",
        "lower_is_better",
    )
    assert rc3 == 1 and payload3["rejected"] is True
    assert any("base table" in e for e in payload3["errors"])


# ---------------------------------------------------------------------------
# 5. Section 5.1 Hard Payload Rejection Matrix (strict fail-closed, 0 writes)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "case_name",
    [
        "malformed_json",
        "duplicate_keys",
        "nan_rate",
        "infinity_rate",
        "negative_count",
        "boolean_sample_size",
        "count_exceeds_events",
        "invalid_polarity",
        "invalid_timestamp_offset",
        "start_ge_end",
        "observed_at_before_window_end",
        "observed_at_epoch_zero",
        "coverage_plus_missing_gt_1",
        "delta_mismatch",
        "cf_only_bias_notes",
        "bidi_override_char",
        "control_char_in_metric",
        "raw_prompts_field",
        "raw_trajectory_field",
        "secret_aws_key",
        "email_in_approved_by",
        "home_path_in_notes",
        "symlink_input",
        "fifo_input",
        "directory_input",
        "oversized_16mib_plus_1",
        "lower_min_samples_floor",
        "lower_min_coverage_floor",
        "raise_max_missing_ceiling",
    ],
)
def test_section_5_1_hard_payload_rejection_matrix(tmp_path: Path, case_name: str):
    case_dir = tmp_path / case_name
    case_dir.mkdir()
    out_sum = case_dir / "uncreated_dir" / "summary.json"

    base_snap = {
        "summary_id": "SNAP-VAL-01",
        "metric_name": "escape_rate",
        "polarity": "lower_is_better",
        "baseline_rate": 0.20,
        "observed_rate": 0.10,
        "sample_size": 25,
        "coverage_rate": 1.0,
        "window_days": 14,
        "observed_at": "2026-12-19T00:00:00Z",
    }

    inp = case_dir / "input.json"
    extra_args: list[str] = []
    expect_boundary = False

    if case_name == "malformed_json":
        inp.write_text("{not valid json", encoding="utf-8")
    elif case_name == "duplicate_keys":
        inp.write_text(
            '{"summary_id":"A","summary_id":"B","metric_name":"m","polarity":"lower_is_better",'
            '"baseline_rate":0.2,"observed_rate":0.1,"sample_size":20,"coverage_rate":1.0,'
            '"window_days":7,"observed_at":"2026-12-19T00:00:00Z"}',
            encoding="utf-8",
        )
    elif case_name == "nan_rate":
        inp.write_text(
            '{"summary_id":"A","metric_name":"m","polarity":"lower_is_better",'
            '"baseline_rate":NaN,"observed_rate":0.1,"sample_size":20,"coverage_rate":1.0,'
            '"window_days":7,"observed_at":"2026-12-19T00:00:00Z"}',
            encoding="utf-8",
        )
    elif case_name == "infinity_rate":
        inp.write_text(
            '{"summary_id":"A","metric_name":"m","polarity":"lower_is_better",'
            '"baseline_rate":0.2,"observed_rate":Infinity,"sample_size":20,"coverage_rate":1.0,'
            '"window_days":7,"observed_at":"2026-12-19T00:00:00Z"}',
            encoding="utf-8",
        )
    elif case_name == "negative_count":
        snap = dict(base_snap)
        snap.pop("baseline_rate")
        snap.pop("observed_rate")
        snap.update({"baseline_count": -1, "baseline_events": 20, "observed_count": 2, "observed_events": 20})
        inp.write_text(json.dumps(snap), encoding="utf-8")
    elif case_name == "boolean_sample_size":
        snap = dict(base_snap, sample_size=True)
        inp.write_text(json.dumps(snap), encoding="utf-8")
    elif case_name == "count_exceeds_events":
        snap = dict(base_snap)
        snap.pop("baseline_rate")
        snap.pop("observed_rate")
        snap.update({"baseline_count": 25, "baseline_events": 20, "observed_count": 2, "observed_events": 20})
        inp.write_text(json.dumps(snap), encoding="utf-8")
    elif case_name == "invalid_polarity":
        inp.write_text(json.dumps(dict(base_snap, polarity="sideways")), encoding="utf-8")
    elif case_name == "invalid_timestamp_offset":
        inp.write_text(
            json.dumps(dict(base_snap, observed_at="2026-12-26T00:00:00+02:00")),
            encoding="utf-8",
        )
    elif case_name == "start_ge_end":
        snap = dict(base_snap)
        snap.pop("window_days")
        snap["start_utc"] = "2026-12-19T00:00:00Z"
        snap["end_utc"] = "2026-12-15T00:00:00Z"
        inp.write_text(json.dumps(snap), encoding="utf-8")
    elif case_name == "observed_at_before_window_end":
        snap = dict(base_snap)
        snap.pop("window_days")
        snap["start_utc"] = "2026-12-05T00:00:00Z"
        snap["end_utc"] = "2026-12-19T00:00:00Z"
        snap["observed_at"] = "2026-12-15T00:00:00Z"
        inp.write_text(json.dumps(snap), encoding="utf-8")
    elif case_name == "observed_at_epoch_zero":
        inp.write_text(
            json.dumps(dict(base_snap, observed_at="1970-01-01T00:00:00Z")),
            encoding="utf-8",
        )
    elif case_name == "coverage_plus_missing_gt_1":
        inp.write_text(
            json.dumps(dict(base_snap, coverage_rate=0.85, missing_data_rate=0.20)),
            encoding="utf-8",
        )
    elif case_name == "delta_mismatch":
        inp.write_text(json.dumps(dict(base_snap, delta=-0.25)), encoding="utf-8")
    elif case_name == "cf_only_bias_notes":
        inp.write_text(
            json.dumps(dict(base_snap, selection_bias_notes="\u200b\ufeff\u2060")),
            encoding="utf-8",
        )
    elif case_name == "bidi_override_char":
        inp.write_text(
            json.dumps(dict(base_snap, selection_bias_notes="clean \u202e override")),
            encoding="utf-8",
        )
    elif case_name == "control_char_in_metric":
        inp.write_text(
            json.dumps(dict(base_snap, metric_name="escape\x07rate")),
            encoding="utf-8",
        )
    elif case_name == "raw_prompts_field":
        expect_boundary = True
        inp.write_text(
            json.dumps(dict(base_snap, raw_prompts=["secret user prompt"])),
            encoding="utf-8",
        )
    elif case_name == "raw_trajectory_field":
        expect_boundary = True
        inp.write_text(
            json.dumps(dict(base_snap, raw_trajectory=[{"step": 1}])),
            encoding="utf-8",
        )
    elif case_name == "secret_aws_key":
        expect_boundary = True
        fake_key = "AK" + "IA" + "0123456789ABCDEF"
        inp.write_text(
            json.dumps(dict(base_snap, selection_bias_notes=f"leaked {fake_key}")),
            encoding="utf-8",
        )
    elif case_name == "email_in_approved_by":
        expect_boundary = True
        fake_email = "person" + "@" + "example.invalid"
        inp.write_text(json.dumps(dict(base_snap, approved_by=fake_email)), encoding="utf-8")
    elif case_name == "home_path_in_notes":
        expect_boundary = True
        fake_path = "/" + "ho" + "me/alice/private/file.txt"
        inp.write_text(
            json.dumps(dict(base_snap, selection_bias_notes=f"copied from {fake_path}")),
            encoding="utf-8",
        )
    elif case_name == "symlink_input":
        real = case_dir / "real.json"
        real.write_text(json.dumps(base_snap), encoding="utf-8")
        inp.symlink_to(real)
    elif case_name == "fifo_input":
        os.mkfifo(inp)
    elif case_name == "directory_input":
        inp.mkdir()
    elif case_name == "oversized_16mib_plus_1":
        with open(inp, "wb") as fh:
            fh.truncate(16 * 1024 * 1024 + 1)
    elif case_name == "lower_min_samples_floor":
        inp.write_text(json.dumps(base_snap), encoding="utf-8")
        extra_args = ["--min-samples", "5"]
    elif case_name == "lower_min_coverage_floor":
        inp.write_text(json.dumps(base_snap), encoding="utf-8")
        extra_args = ["--min-coverage", "0.50"]
    elif case_name == "raise_max_missing_ceiling":
        inp.write_text(json.dumps(base_snap), encoding="utf-8")
        extra_args = ["--max-missing", "0.35"]

    rc, payload, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(inp),
        "--out-summary",
        str(out_sum),
        *extra_args,
    )
    assert rc == 1
    assert payload["ok"] is False and payload["rejected"] is True
    assert payload["errors"]
    assert "outcome" not in payload
    if expect_boundary:
        assert payload["boundary_violation"] is True
    assert not out_sum.exists()
    assert not out_sum.parent.exists()


# ---------------------------------------------------------------------------
# 6. Section 5.2 Statistical Sufficiency Thresholds Matrix
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "expected_reason_substr"),
    [
        ({"sample_size": 9}, "cohort_size"),
        ({"sample_size": 0}, "cohort_size"),
        ({"coverage_rate": 0.79, "missing_data_rate": 0.20}, "coverage_rate"),
        ({"coverage_rate": 0.79, "missing_data_rate": 0.21}, "missing_data_rate"),
        ({"window_days": 3.0}, "window_days"),
    ],
)
def test_section_5_2_underpowered_never_helped_or_regressed(
    tmp_path: Path, overrides: dict, expected_reason_substr: str
):
    snap = {
        "summary_id": "SNAP-UNDERPOWERED-01",
        "metric_name": "post_merge_p1_escape_rate",
        "polarity": "lower_is_better",
        "baseline_rate": 0.50,
        "observed_rate": 0.01,  # huge apparent improvement that MUST NOT clear sufficiency
        "sample_size": 50,
        "coverage_rate": 0.95,
        "missing_data_rate": 0.05,
        "window_days": 14.0,
        "observed_at": "2026-12-19T00:00:00Z",
    }
    snap.update(overrides)
    inp = tmp_path / "underpowered.json"
    inp.write_text(json.dumps(snap), encoding="utf-8")

    rc, payload, _ = _run_collect("--source-kind", "metrics-json", "--input", str(inp))
    assert rc == 0 and payload["ok"] is True and payload["rejected"] is False
    assert payload["outcome"]["status"] == "inconclusive"
    assert payload["classification"]["sufficient"] is False
    assert any(
        expected_reason_substr in r for r in payload["classification"]["sufficiency_reasons"]
    )


# ---------------------------------------------------------------------------
# 7. Safe Atomic File Output & Closed-Loop Pipe into pollard_record.py
# ---------------------------------------------------------------------------


def test_out_summary_safety_force_symlink_fifo_dir_and_private_mode(tmp_path: Path):
    snap = {
        "summary_id": "SNAP-SAFE-OUT-01",
        "metric_name": "escape_rate",
        "polarity": "lower_is_better",
        "baseline_rate": 0.20,
        "observed_rate": 0.10,
        "sample_size": 25,
        "coverage_rate": 1.0,
        "window_days": 14,
        "observed_at": "2026-12-19T00:00:00Z",
    }
    inp = tmp_path / "snap.json"
    inp.write_text(json.dumps(snap), encoding="utf-8")

    out_priv = tmp_path / "private_summary.json"
    rc, payload, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(inp),
        "--out-summary",
        str(out_priv),
        "--visibility",
        "private",
    )
    assert rc == 0 and payload["ok"] is True
    assert stat.S_IMODE(out_priv.stat().st_mode) == 0o600

    # Refuses overwrite without --force
    rc_dup, payload_dup, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(inp),
        "--out-summary",
        str(out_priv),
    )
    assert rc_dup == 1 and payload_dup["rejected"] is True

    # Allows overwrite with --force
    rc_force, payload_force, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(inp),
        "--out-summary",
        str(out_priv),
        "--force",
        "--visibility",
        "private",
    )
    assert rc_force == 0 and payload_force["ok"] is True
    assert stat.S_IMODE(out_priv.stat().st_mode) == 0o600

    # Refuses symlink, FIFO, and directory EVEN WITH --force
    sym_target = tmp_path / "untouched.json"
    sym_target.write_text("untouched\n", encoding="utf-8")
    sym_out = tmp_path / "sym_out.json"
    sym_out.symlink_to(sym_target)
    rc_sym, payload_sym, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(inp),
        "--out-summary",
        str(sym_out),
        "--force",
    )
    assert rc_sym == 1 and payload_sym["rejected"] is True
    assert sym_target.read_text(encoding="utf-8") == "untouched\n"

    fifo_out = tmp_path / "fifo_out.json"
    os.mkfifo(fifo_out)
    rc_fifo, payload_fifo, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(inp),
        "--out-summary",
        str(fifo_out),
        "--force",
    )
    assert rc_fifo == 1 and payload_fifo["rejected"] is True

    dir_out = tmp_path / "dir_out"
    dir_out.mkdir()
    rc_dir, payload_dir, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(inp),
        "--out-summary",
        str(dir_out),
        "--force",
    )
    assert rc_dir == 1 and payload_dir["rejected"] is True


def test_closed_loop_apply_record_underpowered_and_helped_and_validation(tmp_path: Path):
    rec_path, src_dir = _make_adopted_pollard_record(tmp_path, record_id="POLL-LOOP-01")
    rec_bytes_before = rec_path.read_bytes()

    # Case A: Underpowered shadow log -> inconclusive -> piped cleanly into pollard_record.py + validated
    under_base = _build_shadow_rows(
        start_dt=datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc),
        count=12,
        step_hours=12,
        positive_count=6,
        style="b5_line",
    )
    under_obs = _build_shadow_rows(
        start_dt=datetime(2026, 12, 5, 1, 0, tzinfo=timezone.utc),
        count=5,  # < 10 samples -> inconclusive
        step_hours=12,
        positive_count=0,
        style="b5_line",
    )
    under_log = tmp_path / "under.jsonl"
    under_log.write_text(
        "\n".join(json.dumps(r) for r in (under_base + under_obs)) + "\n",
        encoding="utf-8",
    )
    out_rec_a = tmp_path / "record_inconclusive.json"
    out_sum_a = tmp_path / "summary_inconclusive.json"

    rc_a, payload_a, _ = _run_collect(
        "--source-kind",
        "shadow-jsonl",
        "--input",
        str(under_log),
        "--split-at",
        "2026-12-05T00:00:00Z",
        "--summary-id",
        "ALSP-LOOP-UNDER-01",
        "--metric-name",
        "b5_unavailable_rate",
        "--apply-record",
        str(rec_path),
        "--out-record",
        str(out_rec_a),
        "--out-summary",
        str(out_sum_a),
        "--sources-root",
        str(src_dir),
        "--brief-root",
        str(rec_path.parent),
        "--require-verified-sources",
        "--authority",
        "alephspect-steward",
    )
    assert rc_a == 0 and payload_a["ok"] is True
    assert payload_a["outcome"]["status"] == "inconclusive"
    assert payload_a["record_apply"]["validation"]["ok"] is True
    assert payload_a["record_apply"]["validation"]["sources_verified"] is True
    assert rec_path.read_bytes() == rec_bytes_before  # original never modified!

    written_a = json.loads(out_rec_a.read_text(encoding="utf-8"))
    assert written_a["outcome"]["status"] == "inconclusive"
    assert written_a["outcome"]["evidence_ref"] == "alephspect:ALSP-LOOP-UNDER-01"

    # Case B: Sufficient improvement -> helped -> piped cleanly + verified against --previous
    good_obs = _build_shadow_rows(
        start_dt=datetime(2026, 12, 5, 1, 0, tzinfo=timezone.utc),
        count=20,
        step_hours=12,
        positive_count=1,
        style="b5_line",
    )
    good_log = tmp_path / "good.jsonl"
    good_log.write_text(
        "\n".join(json.dumps(r) for r in (under_base + good_obs)) + "\n",
        encoding="utf-8",
    )
    out_rec_b = tmp_path / "record_helped.json"
    rc_b, payload_b, _ = _run_collect(
        "--source-kind",
        "shadow-jsonl",
        "--input",
        str(good_log),
        "--split-at",
        "2026-12-05T00:00:00Z",
        "--summary-id",
        "ALSP-LOOP-HELPED-01",
        "--metric-name",
        "b5_unavailable_rate",
        "--apply-record",
        str(rec_path),
        "--out-record",
        str(out_rec_b),
        "--sources-root",
        str(src_dir),
        "--brief-root",
        str(rec_path.parent),
        "--require-verified-sources",
    )
    assert rc_b == 0 and payload_b["ok"] is True
    assert payload_b["outcome"]["status"] == "helped"

    val_rc, val_rep = _run_validate(
        str(out_rec_b),
        "--previous",
        str(rec_path),
        "--sources-root",
        str(src_dir),
        "--brief-root",
        str(rec_path.parent),
    )
    assert val_rc == 0 and val_rep["ok"] is True and val_rep["errors"] == []


def test_closed_loop_guards_distinct_out_supersede_adoption_and_causal_time(tmp_path: Path):
    # 1. Refuses --out-record pointing to --apply-record without --in-place
    rec_path, src_dir = _make_adopted_pollard_record(tmp_path / "c1", record_id="POLL-G-1")
    snap = {
        "summary_id": "SNAP-G-01",
        "metric_name": "escape_rate",
        "polarity": "lower_is_better",
        "baseline_rate": 0.20,
        "observed_rate": 0.10,
        "sample_size": 20,
        "coverage_rate": 1.0,
        "window_days": 7,
        "observed_at": "2026-12-19T00:00:00Z",
    }
    inp = tmp_path / "snap.json"
    inp.write_text(json.dumps(snap), encoding="utf-8")

    rc_same, p_same, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(inp),
        "--apply-record",
        str(rec_path),
        "--out-record",
        str(rec_path),
    )
    assert rc_same == 1 and p_same["rejected"] is True

    # 2. Refuses outcome before adoption.observed_at (2026-12-05T00:00:00Z)
    early_snap = dict(snap, observed_at="2026-12-04T00:00:00Z")
    early_inp = tmp_path / "early.json"
    early_inp.write_text(json.dumps(early_snap), encoding="utf-8")
    out_early = tmp_path / "early_out.json"
    rc_early, p_early, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(early_inp),
        "--apply-record",
        str(rec_path),
        "--out-record",
        str(out_early),
    )
    assert rc_early == 1 and p_early["rejected"] is True
    assert not out_early.exists()

    # 3. Refuses record whose adoption is still UNKNOWN
    unadopted_rec, _ = _make_adopted_pollard_record(
        tmp_path / "c2", record_id="POLL-G-2", adoption_status=None
    )
    out_unad = tmp_path / "unad_out.json"
    rc_unad, p_unad, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(inp),
        "--apply-record",
        str(unadopted_rec),
        "--out-record",
        str(out_unad),
    )
    assert rc_unad == 1 and p_unad["rejected"] is True
    assert not out_unad.exists()

    # 4. Refuses overwriting prior outcome without --supersede (and leaves --out-summary unwritten); succeeds with --supersede
    prior_rec, prior_src = _make_adopted_pollard_record(
        tmp_path / "c3", record_id="POLL-G-3", with_outcome=True
    )
    out_sup_fail = tmp_path / "sup_fail.json"
    sum_sup_fail = tmp_path / "sup_fail_dir" / "sum.json"
    rc_sf, p_sf, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(inp),
        "--apply-record",
        str(prior_rec),
        "--out-record",
        str(out_sup_fail),
        "--out-summary",
        str(sum_sup_fail),
        "--sources-root",
        str(prior_src),
        "--brief-root",
        str(prior_rec.parent),
    )
    assert rc_sf == 1 and p_sf["rejected"] is True
    assert not out_sup_fail.exists()
    assert not sum_sup_fail.exists()
    assert not sum_sup_fail.parent.exists()

    out_sup_ok = tmp_path / "sup_ok.json"
    rc_so, p_so, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(inp),
        "--apply-record",
        str(prior_rec),
        "--out-record",
        str(out_sup_ok),
        "--supersede",
        "--sources-root",
        str(prior_src),
        "--brief-root",
        str(prior_rec.parent),
    )
    assert rc_so == 0 and p_so["ok"] is True
    assert p_so["outcome"]["status"] == "helped"

    # 5. Rejects record id mismatch when summary declares a different pollard_record_id
    mismatch_inp = tmp_path / "mismatch.json"
    mismatch_inp.write_text(json.dumps(dict(snap, pollard_record_id="POLL-OTHER-99")), encoding="utf-8")
    out_mm = tmp_path / "mm_out.json"
    rc_mm, p_mm, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(mismatch_inp),
        "--apply-record",
        str(rec_path),
        "--out-record",
        str(out_mm),
        "--sources-root",
        str(src_dir),
        "--brief-root",
        str(rec_path.parent),
    )
    assert rc_mm == 1 and p_mm["rejected"] is True
    assert not out_mm.exists()

    # 6. Explicit --in-place updates atomically and inherits private visibility for --out-summary
    priv_rec, priv_src = _make_adopted_pollard_record(
        tmp_path / "c4", record_id="POLL-PRIV-1", visibility="private"
    )
    priv_sum = tmp_path / "c4" / "priv_sum.json"
    rc_ip, p_ip, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(inp),
        "--apply-record",
        str(priv_rec),
        "--in-place",
        "--out-summary",
        str(priv_sum),
        "--sources-root",
        str(priv_src),
        "--brief-root",
        str(priv_rec.parent),
    )
    assert rc_ip == 0 and p_ip["ok"] is True
    assert p_ip["record_apply"]["in_place"] is True
    assert stat.S_IMODE(priv_sum.stat().st_mode) == 0o600
    assert json.loads(priv_rec.read_text(encoding="utf-8"))["outcome"]["status"] == "helped"


def test_sqlite_null_missing_ratio_epoch_ts_and_parameterized_filter_value(tmp_path: Path):
    db_path = tmp_path / "epoch_nulls.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE runs (ts REAL, label TEXT, tag TEXT)")
    b0 = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc).timestamp()
    for i in range(12):
        conn.execute("INSERT INTO runs VALUES (?, ?, ?)", (b0 + i * 43200, "defect" if i < 6 else "ok", "prod"))
    o0 = datetime(2026, 12, 12, 0, 0, tzinfo=timezone.utc).timestamp()
    for i in range(15):
        # 5 NULL rows out of 15 -> 33.3% missing -> trips §5.2 -> inconclusive
        lbl = None if i >= 10 else "ok"
        conn.execute("INSERT INTO runs VALUES (?, ?, ?)", (o0 + i * 43200, lbl, "prod"))
    conn.commit()
    conn.close()

    rc, payload, _ = _run_collect(
        "--source-kind",
        "sqlite-events",
        "--input",
        str(db_path),
        "--table",
        "runs",
        "--timestamp-col",
        "ts",
        "--outcome-col",
        "label",
        "--filter-col",
        "tag",
        "--filter-value",
        "prod",
        "--split-at",
        "2026-12-12T00:00:00Z",
        "--summary-id",
        "ALSP-SQLITE-MISSING-01",
        "--metric-name",
        "defect_rate",
        "--polarity",
        "lower_is_better",
    )
    assert rc == 0 and payload["ok"] is True
    assert payload["outcome"]["status"] == "inconclusive"
    assert payload["counts"]["observed_missing"] == 5

    # Parameterized --filter-value with SQLi payload matches 0 rows safely (no injection!)
    rc_sqli, p_sqli, _ = _run_collect(
        "--source-kind",
        "sqlite-events",
        "--input",
        str(db_path),
        "--table",
        "runs",
        "--timestamp-col",
        "ts",
        "--outcome-col",
        "label",
        "--filter-col",
        "tag",
        "--filter-value",
        "x' OR '1'='1",
        "--split-at",
        "2026-12-12T00:00:00Z",
        "--summary-id",
        "ALSP-SQLITE-PARAM-01",
        "--metric-name",
        "defect_rate",
        "--polarity",
        "lower_is_better",
    )
    assert rc_sqli == 1 and p_sqli["rejected"] is True
    assert any("zero rows" in e for e in p_sqli["errors"])


def test_shadow_jsonl_custom_event_field_and_cli_error_json_no_traceback(tmp_path: Path):
    rows = []
    b0 = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
    for i in range(12):
        rows.append(
            {
                "ts": (b0 + timedelta(hours=12 * i)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "verdict_code": "PASS" if i < 6 else "FAIL",
            }
        )
    o0 = datetime(2026, 12, 12, 0, 0, tzinfo=timezone.utc)
    for i in range(16):
        rows.append(
            {
                "ts": (o0 + timedelta(hours=12 * i)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "verdict_code": "PASS" if i < 14 else "FAIL",
            }
        )
    log_path = tmp_path / "custom.jsonl"
    log_path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    rc, payload, _ = _run_collect(
        "--source-kind",
        "shadow-jsonl",
        "--input",
        str(log_path),
        "--split-at",
        "2026-12-12T00:00:00Z",
        "--summary-id",
        "ALSP-CUSTOM-01",
        "--metric-name",
        "verified_fix_rate",
        "--polarity",
        "higher_is_better",
        "--event-field",
        "verdict_code",
        "--positive-values",
        "PASS",
        "--negative-values",
        "FAIL",
    )
    assert rc == 0 and payload["ok"] is True
    assert payload["outcome"]["status"] == "helped"
    assert abs(payload["summary"]["defect_escape_delta"]["delta"] - (14 / 16 - 0.5)) <= 1e-9

    # Malformed CLI argument emits clean structured JSON and exit 1 (zero tracebacks)
    rc_cli, p_cli, _ = _run_collect("--source-kind", "metrics-json", "--min-samples", "not-an-int")
    assert rc_cli == 1 and p_cli["ok"] is False and p_cli["rejected"] is True


# ---------------------------------------------------------------------------
# 8. Round 2 Opus Review Closure Tests (P1-1, P2-1..P2-5, P3-1..P3-6)
# ---------------------------------------------------------------------------


def test_p1_1_post_adoption_window_enforcement(tmp_path: Path):
    """P1-1: Pre-adoption or straddling windows MUST fail closed via §5.1; start_utc == adoption.observed_at accepted."""
    # Record has adoption.observed_at == 2026-12-05T00:00:00Z
    rec_path, src_dir = _make_adopted_pollard_record(tmp_path / "rec", record_id="POLL-P1-1")
    rec_bytes_before = rec_path.read_bytes()

    base_metrics = {
        "summary_id": "SNAP-P1-1",
        "metric_name": "post_merge_p1_escape_rate",
        "polarity": "lower_is_better",
        "baseline_rate": 0.30,
        "observed_rate": 0.05,
        "sample_size": 40,
        "coverage_rate": 0.95,
        "missing_data_rate": 0.05,
    }

    # (a) Window wholly before adoption.observed_at (2026-11-20 .. 2026-12-04) -> REJECTED
    wholly_pre = dict(
        base_metrics,
        start_utc="2026-11-20T00:00:00Z",
        end_utc="2026-12-04T00:00:00Z",
        observed_at="2026-12-06T00:00:00Z",
    )
    pre_inp = tmp_path / "wholly_pre.json"
    pre_inp.write_text(json.dumps(wholly_pre), encoding="utf-8")
    out_pre = tmp_path / "no_pre" / "rec.json"
    sum_pre = tmp_path / "no_pre" / "sum.json"
    rc_pre, p_pre, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(pre_inp),
        "--apply-record",
        str(rec_path),
        "--out-record",
        str(out_pre),
        "--out-summary",
        str(sum_pre),
        "--sources-root",
        str(src_dir),
        "--brief-root",
        str(rec_path.parent),
    )
    assert rc_pre == 1 and p_pre["ok"] is False and p_pre["rejected"] is True
    assert not out_pre.exists() and not sum_pre.exists() and not out_pre.parent.exists()

    # (b) Window straddling adoption.observed_at (2026-12-01 .. 2026-12-15) -> REJECTED
    straddle = dict(
        base_metrics,
        start_utc="2026-12-01T00:00:00Z",
        end_utc="2026-12-15T00:00:00Z",
        observed_at="2026-12-15T00:00:00Z",
    )
    str_inp = tmp_path / "straddle.json"
    str_inp.write_text(json.dumps(straddle), encoding="utf-8")
    out_str = tmp_path / "no_str" / "rec.json"
    rc_str, p_str, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(str_inp),
        "--apply-record",
        str(rec_path),
        "--out-record",
        str(out_str),
        "--sources-root",
        str(src_dir),
        "--brief-root",
        str(rec_path.parent),
    )
    assert rc_str == 1 and p_str["ok"] is False and p_str["rejected"] is True
    assert not out_str.exists() and not out_str.parent.exists()

    # (c) metrics-json with window_days: 10 ending at adoption.observed_at -> start_utc is 2026-11-25 -> REJECTED
    wd_pre = dict(
        base_metrics,
        window_days=10,
        observed_at="2026-12-05T00:00:00Z",
    )
    wd_inp = tmp_path / "wd_pre.json"
    wd_inp.write_text(json.dumps(wd_pre), encoding="utf-8")
    out_wd = tmp_path / "no_wd" / "rec.json"
    rc_wd, p_wd, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(wd_inp),
        "--apply-record",
        str(rec_path),
        "--out-record",
        str(out_wd),
        "--sources-root",
        str(src_dir),
        "--brief-root",
        str(rec_path.parent),
    )
    assert rc_wd == 1 and p_wd["ok"] is False and p_wd["rejected"] is True
    assert not out_wd.exists() and not out_wd.parent.exists()

    # (d) Exact boundary start_utc == adoption.observed_at (2026-12-05 .. 2026-12-15) -> ACCEPTED
    exact_post = dict(
        base_metrics,
        start_utc="2026-12-05T00:00:00Z",
        end_utc="2026-12-15T00:00:00Z",
        observed_at="2026-12-15T00:00:00Z",
    )
    ex_inp = tmp_path / "exact_post.json"
    ex_inp.write_text(json.dumps(exact_post), encoding="utf-8")
    out_ex = tmp_path / "exact_ok" / "rec.json"
    rc_ex, p_ex, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(ex_inp),
        "--apply-record",
        str(rec_path),
        "--out-record",
        str(out_ex),
        "--sources-root",
        str(src_dir),
        "--brief-root",
        str(rec_path.parent),
        "--require-verified-sources",
    )
    assert rc_ex == 0 and p_ex["ok"] is True and p_ex["rejected"] is False
    assert p_ex["outcome"]["status"] == "helped"
    assert p_ex["record_apply"]["validation"]["ok"] is True
    assert rec_path.read_bytes() == rec_bytes_before

    # (e) end_utc > observed_at (via --observed-at earlier than end_utc) -> REJECTED
    out_end = tmp_path / "no_end" / "rec.json"
    rc_end, p_end, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(ex_inp),
        "--observed-at",
        "2026-12-14T00:00:00Z",
        "--apply-record",
        str(rec_path),
        "--out-record",
        str(out_end),
    )
    assert rc_end == 1 and p_end["ok"] is False and p_end["rejected"] is True
    assert not out_end.exists()


def test_p2_1_contradictory_counts_and_rates_rejected(tmp_path: Path):
    """P2-1: Contradictory explicit coverage_rate/rates vs counts MUST hard-reject under §5.1."""
    common = {
        "summary_id": "SNAP-P2-1",
        "metric_name": "post_merge_p1_escape_rate",
        "polarity": "lower_is_better",
        "baseline_rate": 0.30,
        "observed_rate": 0.05,
        "window_days": 14,
        "observed_at": "2026-12-19T00:00:00Z",
    }

    # (a) 10 observed + 90 missing of 100 with contradictory coverage_rate: 1.0 -> §5.1 hard rejection
    bad_sessions = dict(
        common,
        observed_sessions=10,
        missing_sessions=90,
        expected_sessions=100,
        coverage_rate=1.0,
    )
    inp1 = tmp_path / "bad_sessions.json"
    inp1.write_text(json.dumps(bad_sessions), encoding="utf-8")
    rc1, p1, _ = _run_collect("--source-kind", "metrics-json", "--input", str(inp1))
    assert rc1 == 1 and p1["ok"] is False and p1["rejected"] is True
    assert any("coverage_rate" in e for e in p1["errors"])

    # Same exploit using observed_events/missing_count/cohort_size -> §5.1 hard rejection
    bad_events = {
        "summary_id": "SNAP-P2-1B",
        "metric_name": "post_merge_p1_escape_rate",
        "polarity": "lower_is_better",
        "baseline_count": 30,
        "baseline_total": 100,
        "observed_count": 1,
        "observed_total": 10,
        "missing_count": 90,
        "cohort_size": 100,
        "coverage_rate": 1.0,
        "window_days": 14,
        "observed_at": "2026-12-19T00:00:00Z",
    }
    inp2 = tmp_path / "bad_events.json"
    inp2.write_text(json.dumps(bad_events), encoding="utf-8")
    rc2, p2, _ = _run_collect("--source-kind", "metrics-json", "--input", str(inp2))
    assert rc2 == 1 and p2["ok"] is False and p2["rejected"] is True

    # (b) 10 observed + 90 missing of 100 WITHOUT contradictory explicit rate -> recomputed 0.10 < 0.80 -> inconclusive
    honest_low_cov = dict(
        common,
        observed_sessions=10,
        missing_sessions=90,
        expected_sessions=100,
    )
    inp3 = tmp_path / "honest_low_cov.json"
    inp3.write_text(json.dumps(honest_low_cov), encoding="utf-8")
    rc3, p3, _ = _run_collect("--source-kind", "metrics-json", "--input", str(inp3))
    assert rc3 == 0 and p3["ok"] is True
    assert abs(p3["summary"]["coverage_rate"] - 0.10) <= 1e-9
    assert abs(p3["summary"]["missing_data_rate"] - 0.90) <= 1e-9
    assert p3["outcome"]["status"] == "inconclusive"

    # (c) observed_sessions + missing_sessions != expected_sessions -> §5.1 hard rejection
    bad_sum = dict(
        common,
        observed_sessions=10,
        missing_sessions=50,
        expected_sessions=100,
    )
    inp4 = tmp_path / "bad_sum.json"
    inp4.write_text(json.dumps(bad_sum), encoding="utf-8")
    rc4, p4, _ = _run_collect("--source-kind", "metrics-json", "--input", str(inp4))
    assert rc4 == 1 and p4["ok"] is False and p4["rejected"] is True

    # (d) Contradictory missing_data_rate vs missing_sessions/expected_sessions -> §5.1 hard rejection
    bad_miss_rate = dict(
        common,
        observed_sessions=90,
        missing_sessions=10,
        expected_sessions=100,
        coverage_rate=0.90,
        missing_data_rate=0.0,
    )
    inp5 = tmp_path / "bad_miss_rate.json"
    inp5.write_text(json.dumps(bad_miss_rate), encoding="utf-8")
    rc5, p5, _ = _run_collect("--source-kind", "metrics-json", "--input", str(inp5))
    assert rc5 == 1 and p5["ok"] is False and p5["rejected"] is True

    # (e) Contradictory baseline_rate vs baseline_count/baseline_total -> §5.1 hard rejection
    bad_base_rate = {
        "summary_id": "SNAP-P2-1E",
        "metric_name": "escape_rate",
        "polarity": "lower_is_better",
        "baseline_count": 20,
        "baseline_total": 100,
        "observed_count": 5,
        "observed_total": 100,
        "cohort_size": 100,
        "baseline_rate": 0.50,
        "observed_rate": 0.05,
        "window_days": 14,
        "observed_at": "2026-12-19T00:00:00Z",
    }
    inp6 = tmp_path / "bad_base_rate.json"
    inp6.write_text(json.dumps(bad_base_rate), encoding="utf-8")
    rc6, p6, _ = _run_collect("--source-kind", "metrics-json", "--input", str(inp6))
    assert rc6 == 1 and p6["ok"] is False and p6["rejected"] is True

    # (f) Consistent counts + matching explicit rates -> ACCEPTED
    good_all = dict(
        common,
        observed_sessions=90,
        missing_sessions=10,
        expected_sessions=100,
        coverage_rate=0.90,
        missing_data_rate=0.10,
    )
    inp7 = tmp_path / "good_all.json"
    inp7.write_text(json.dumps(good_all), encoding="utf-8")
    rc7, p7, _ = _run_collect("--source-kind", "metrics-json", "--input", str(inp7))
    assert rc7 == 0 and p7["ok"] is True and p7["outcome"]["status"] == "helped"


def test_p2_2_sqlite_uncommitted_wal_and_journal_rejected(tmp_path: Path):
    """P2-2: Non-empty -wal or -journal (or symlink sidecar) MUST fail closed; empty checkpointed WAL succeeds."""
    db_path = tmp_path / "wal_live.sqlite"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA wal_autocheckpoint=0;")
        conn.execute(
            "CREATE TABLE telemetry_events (event_ts TEXT, defect_escaped INTEGER)"
        )
        b0 = datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc)
        for i in range(15):
            ts = (b0 + timedelta(hours=12 * i)).strftime("%Y-%m-%dT%H:%M:%SZ")
            conn.execute("INSERT INTO telemetry_events VALUES (?, ?)", (ts, 1 if i < 6 else 0))
        conn.commit()
        # Checkpoint baseline rows to main DB file
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")

        # Insert observed rows in WAL ONLY (not checkpointed to main DB!)
        o0 = datetime(2026, 12, 5, 0, 0, tzinfo=timezone.utc)
        for i in range(20):
            ts = (o0 + timedelta(hours=12 * i)).strftime("%Y-%m-%dT%H:%M:%SZ")
            conn.execute("INSERT INTO telemetry_events VALUES (?, ?)", (ts, 1 if i < 1 else 0))
        conn.commit()

        wal_file = Path(f"{db_path}-wal")
        assert wal_file.exists() and wal_file.stat().st_size > 0

        # While uncheckpointed WAL exists -> MUST fail closed (NOT silently read stale main DB!)
        rc_wal, p_wal, _ = _run_collect(
            "--source-kind",
            "sqlite-events",
            "--input",
            str(db_path),
            "--table",
            "telemetry_events",
            "--timestamp-col",
            "event_ts",
            "--outcome-col",
            "defect_escaped",
            "--split-at",
            "2026-12-05T00:00:00Z",
            "--summary-id",
            "ALSP-WAL-LIVE",
            "--metric-name",
            "escape_rate",
            "--polarity",
            "lower_is_better",
        )
        assert rc_wal == 1 and p_wal["ok"] is False and p_wal["rejected"] is True
        assert any("-wal" in e for e in p_wal["errors"])

        # Cleanly checkpoint & truncate WAL -> 0-byte -wal succeeds and reads ALL observed rows!
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        assert not wal_file.exists() or wal_file.stat().st_size == 0

        rc_ok, p_ok, _ = _run_collect(
            "--source-kind",
            "sqlite-events",
            "--input",
            str(db_path),
            "--table",
            "telemetry_events",
            "--timestamp-col",
            "event_ts",
            "--outcome-col",
            "defect_escaped",
            "--split-at",
            "2026-12-05T00:00:00Z",
            "--summary-id",
            "ALSP-WAL-CLEAN",
            "--metric-name",
            "escape_rate",
            "--polarity",
            "lower_is_better",
        )
        assert rc_ok == 0 and p_ok["ok"] is True
        assert p_ok["counts"]["observed_labeled"] == 20
        assert p_ok["outcome"]["status"] == "helped"
    finally:
        conn.close()

    # Non-empty -journal sidecar -> MUST fail closed
    journal_file = Path(f"{db_path}-journal")
    journal_file.write_bytes(b"\xd9\xd5\x05\xf9\x20\xa1\x63\xd7" + b"\x00" * 512)
    try:
        rc_j, p_j, _ = _run_collect(
            "--source-kind",
            "sqlite-events",
            "--input",
            str(db_path),
            "--table",
            "telemetry_events",
            "--timestamp-col",
            "event_ts",
            "--outcome-col",
            "defect_escaped",
            "--split-at",
            "2026-12-05T00:00:00Z",
            "--summary-id",
            "ALSP-JOURNAL",
            "--metric-name",
            "escape_rate",
            "--polarity",
            "lower_is_better",
        )
        assert rc_j == 1 and p_j["ok"] is False and p_j["rejected"] is True
        assert any("-journal" in e for e in p_j["errors"])
    finally:
        journal_file.unlink(missing_ok=True)

    # Symlink -wal sidecar (even 0 bytes) -> MUST fail closed
    wal_target = tmp_path / "empty_target"
    wal_target.write_bytes(b"")
    wal_sym = Path(f"{db_path}-wal")
    wal_sym.unlink(missing_ok=True)
    wal_sym.symlink_to(wal_target)
    try:
        rc_sym, p_sym, _ = _run_collect(
            "--source-kind",
            "sqlite-events",
            "--input",
            str(db_path),
            "--table",
            "telemetry_events",
            "--timestamp-col",
            "event_ts",
            "--outcome-col",
            "defect_escaped",
            "--split-at",
            "2026-12-05T00:00:00Z",
            "--summary-id",
            "ALSP-WAL-SYM",
            "--metric-name",
            "escape_rate",
            "--polarity",
            "lower_is_better",
        )
        assert rc_sym == 1 and p_sym["ok"] is False and p_sym["rejected"] is True
    finally:
        wal_sym.unlink(missing_ok=True)


def test_p2_3_unwritable_out_summary_never_mutates_in_place_record(tmp_path: Path):
    """P2-3: Unwritable --out-summary parent with --apply-record --in-place MUST exit 1 and leave record byte-identical."""
    rec_path, src_dir = _make_adopted_pollard_record(tmp_path / "rec", record_id="POLL-P2-3")
    rec_bytes_before = rec_path.read_bytes()
    rec_sha_before = hashlib.sha256(rec_bytes_before).hexdigest()

    snap = {
        "summary_id": "SNAP-P2-3",
        "metric_name": "escape_rate",
        "polarity": "lower_is_better",
        "baseline_rate": 0.25,
        "observed_rate": 0.05,
        "sample_size": 30,
        "coverage_rate": 1.0,
        "window_days": 10,
        "observed_at": "2026-12-19T00:00:00Z",
    }
    inp = tmp_path / "snap.json"
    inp.write_text(json.dumps(snap), encoding="utf-8")

    ro_out_dir = tmp_path / "unwritable_summary_dir"
    ro_out_dir.mkdir()
    os.chmod(ro_out_dir, 0o555)
    try:
        # Direct child in unwritable 0555 dir
        rc1, p1, _ = _run_collect(
            "--source-kind",
            "metrics-json",
            "--input",
            str(inp),
            "--apply-record",
            str(rec_path),
            "--in-place",
            "--out-summary",
            str(ro_out_dir / "summary.json"),
            "--sources-root",
            str(src_dir),
            "--brief-root",
            str(rec_path.parent),
        )
        assert rc1 == 1 and p1["ok"] is False and p1["rejected"] is True
        assert rec_path.read_bytes() == rec_bytes_before
        assert hashlib.sha256(rec_path.read_bytes()).hexdigest() == rec_sha_before

        # Nested non-existent subdir inside unwritable 0555 ancestor
        rc2, p2, _ = _run_collect(
            "--source-kind",
            "metrics-json",
            "--input",
            str(inp),
            "--apply-record",
            str(rec_path),
            "--in-place",
            "--out-summary",
            str(ro_out_dir / "nested" / "summary.json"),
            "--sources-root",
            str(src_dir),
            "--brief-root",
            str(rec_path.parent),
        )
        assert rc2 == 1 and p2["ok"] is False and p2["rejected"] is True
        assert rec_path.read_bytes() == rec_bytes_before
        assert hashlib.sha256(rec_path.read_bytes()).hexdigest() == rec_sha_before
    finally:
        os.chmod(ro_out_dir, 0o755)


def test_p2_4_huge_numbers_and_window_days_overflow_structured_json(tmp_path: Path):
    """P2-4: Huge numbers (window_days=1e6, failed=10**400, timestamp_ms=10**400) emit structured JSON with zero tracebacks."""
    # 1. window_days: 1e6 -> structured §5.1 rejection
    wd_snap = {
        "summary_id": "SNAP-OVF-1",
        "metric_name": "escape_rate",
        "polarity": "lower_is_better",
        "baseline_rate": 0.20,
        "observed_rate": 0.10,
        "sample_size": 25,
        "coverage_rate": 1.0,
        "window_days": 1e6,
        "observed_at": "2026-12-19T00:00:00Z",
    }
    wd_inp = tmp_path / "wd_1e6.json"
    wd_inp.write_text(json.dumps(wd_snap), encoding="utf-8")
    rc1, p1, _ = _run_collect("--source-kind", "metrics-json", "--input", str(wd_inp))
    assert rc1 == 1 and p1["ok"] is False and p1["rejected"] is True

    # 2. window_days: 3651 (> 3650 max) -> rejected
    wd_inp2 = tmp_path / "wd_3651.json"
    wd_inp2.write_text(json.dumps(dict(wd_snap, window_days=3651)), encoding="utf-8")
    rc2, p2, _ = _run_collect("--source-kind", "metrics-json", "--input", str(wd_inp2))
    assert rc2 == 1 and p2["ok"] is False and p2["rejected"] is True

    # 3. failed: 10**400 in shadow-jsonl -> structured §5.1 rejection, zero traceback
    huge_int_str = "1" + ("0" * 400)
    log_huge_fail = tmp_path / "huge_fail.jsonl"
    log_huge_fail.write_text(
        f'{{"ts": "2026-12-01T00:00:00Z", "failed": {huge_int_str}}}\n'
        '{"ts": "2026-12-10T00:00:00Z", "failed": 0}\n',
        encoding="utf-8",
    )
    rc3, p3, _ = _run_collect(
        "--source-kind",
        "shadow-jsonl",
        "--input",
        str(log_huge_fail),
        "--split-at",
        "2026-12-05T00:00:00Z",
        "--summary-id",
        "ALSP-OVF-FAIL",
        "--metric-name",
        "fail_rate",
        "--polarity",
        "lower_is_better",
        "--event-field",
        "failed",
    )
    assert rc3 == 1 and p3["ok"] is False and p3["rejected"] is True

    # 4. timestamp_ms: 10**400 in shadow-jsonl -> structured §5.1 rejection, zero traceback
    log_huge_ts = tmp_path / "huge_ts.jsonl"
    log_huge_ts.write_text(
        f'{{"timestamp_ms": {huge_int_str}, "available": true}}\n'
        '{"ts": "2026-12-10T00:00:00Z", "available": true}\n',
        encoding="utf-8",
    )
    rc4, p4, _ = _run_collect(
        "--source-kind",
        "shadow-jsonl",
        "--input",
        str(log_huge_ts),
        "--split-at",
        "2026-12-05T00:00:00Z",
        "--summary-id",
        "ALSP-OVF-TS",
        "--metric-name",
        "b5_unavailable_rate",
    )
    assert rc4 == 1 and p4["ok"] is False and p4["rejected"] is True

    # 5. baseline_count / cohort_size = 10**400 in metrics-json -> structured §5.1 rejection, zero traceback
    huge_metrics = tmp_path / "huge_metrics.json"
    huge_metrics.write_text(
        '{"summary_id":"SNAP-OVF-M","metric_name":"escape_rate","polarity":"lower_is_better",'
        f'"baseline_count":{huge_int_str},"baseline_events":{huge_int_str},'
        '"observed_count":1,"observed_events":20,"window_days":10,"observed_at":"2026-12-19T00:00:00Z"}',
        encoding="utf-8",
    )
    rc5, p5, _ = _run_collect("--source-kind", "metrics-json", "--input", str(huge_metrics))
    assert rc5 == 1 and p5["ok"] is False and p5["rejected"] is True


def test_p2_5_linear_email_hygiene_no_redos(tmp_path: Path):
    """P2-5: Linear-time email & secret scanners finish 100,000-char adversarial inputs in < 0.1s."""
    mod = _load_collector_module()

    adversarial_inputs: list[tuple[str, bool]] = [
        (("a.a." * 25_000) + "!", False),
        (("a" * 50_000) + "@" + ("b" * 50_000), False),
        ("a@" * 50_000, False),
        ("a.b@" * 25_000, False),
        (("xo" + "xb-") * 20_000 + "-", True),
        ("-----BEGIN " * 10_000, False),
    ]
    for sample, expect_violated in adversarial_inputs:
        errs: list[str] = []
        t0 = time.perf_counter()
        violated = mod._scan_text_for_hygiene(sample, "bench", errs)
        elapsed = time.perf_counter() - t0
        assert elapsed < 0.1, f"ReDoS regression: scan took {elapsed:.4f}s (> 0.1s)"
        assert violated is expect_violated

    # Positive & negative accuracy checks on email detector
    assert mod._contains_email("contact person" + "@" + "example.invalid for details") is True
    assert mod._contains_email("alice.smith+tag" + "@" + "sub.corp.org.") is True
    assert mod._contains_email("source" + "@" + "L1-L3") is False
    assert mod._contains_email("v1.0" + "@" + "2026-12-19T00:00:00Z") is False

    # CLI end-to-end with 100,000-char adversarial bias notes completes swiftly
    snap = {
        "summary_id": "SNAP-REDOS-01",
        "metric_name": "escape_rate",
        "polarity": "lower_is_better",
        "baseline_rate": 0.20,
        "observed_rate": 0.10,
        "sample_size": 30,
        "coverage_rate": 1.0,
        "window_days": 14,
        "observed_at": "2026-12-19T00:00:00Z",
        "selection_bias_notes": ("a.a." * 25_000) + "!",
    }
    inp = tmp_path / "redos.json"
    inp.write_text(json.dumps(snap), encoding="utf-8")
    t0 = time.perf_counter()
    rc, payload, _ = _run_collect("--source-kind", "metrics-json", "--input", str(inp))
    elapsed = time.perf_counter() - t0
    assert rc == 0 and payload["ok"] is True
    assert elapsed < 5.0


def test_p3_1_no_silent_field_guessing_or_success_inversion(tmp_path: Path):
    """P3-1: Reject unrecognized custom shadow metric without --event-field, and never treat success:true == failed:true."""
    b_rows = _build_shadow_rows(
        start_dt=datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc),
        count=12,
        step_hours=12,
        positive_count=6,
        style="b5_line",
    )
    o_rows = _build_shadow_rows(
        start_dt=datetime(2026, 12, 5, 0, 0, tzinfo=timezone.utc),
        count=20,
        step_hours=12,
        positive_count=1,
        style="b5_line",
    )
    b5_log = tmp_path / "b5.jsonl"
    b5_log.write_text("\n".join(json.dumps(r) for r in (b_rows + o_rows)) + "\n", encoding="utf-8")

    # (a) Unrecognized custom --metric-name WITHOUT --event-field -> REJECTED (no silent alias to unavailability!)
    rc_custom, p_custom, _ = _run_collect(
        "--source-kind",
        "shadow-jsonl",
        "--input",
        str(b5_log),
        "--split-at",
        "2026-12-05T00:00:00Z",
        "--summary-id",
        "ALSP-P3-1A",
        "--metric-name",
        "custom_unrecognized_metric",
        "--polarity",
        "lower_is_better",
    )
    assert rc_custom == 1 and p_custom["ok"] is False and p_custom["rejected"] is True

    # (b) Rows with {"success": true/false}: ambiguous with lower_is_better unless --positive-values given
    succ_rows = []
    b0 = datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc)
    for i in range(12):
        succ_rows.append(
            {
                "ts": (b0 + timedelta(hours=12 * i)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "success": i >= 6,  # 50% success (50% failure)
            }
        )
    o0 = datetime(2026, 12, 5, 0, 0, tzinfo=timezone.utc)
    for i in range(20):
        succ_rows.append(
            {
                "ts": (o0 + timedelta(hours=12 * i)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "success": i >= 2,  # 90% success (10% failure)
            }
        )
    succ_log = tmp_path / "success_rows.jsonl"
    succ_log.write_text("\n".join(json.dumps(r) for r in succ_rows) + "\n", encoding="utf-8")

    # Ambiguous: --event-field success + --polarity lower_is_better without --positive-values -> REJECTED!
    rc_amb, p_amb, _ = _run_collect(
        "--source-kind",
        "shadow-jsonl",
        "--input",
        str(succ_log),
        "--split-at",
        "2026-12-05T00:00:00Z",
        "--summary-id",
        "ALSP-P3-1B",
        "--metric-name",
        "task_failure_rate",
        "--polarity",
        "lower_is_better",
        "--event-field",
        "success",
    )
    assert rc_amb == 1 and p_amb["ok"] is False and p_amb["rejected"] is True

    # Explicit mapping: --event-field success --positive-values false --negative-values true -> failure rate 0.50 -> 0.10 (helped!)
    rc_inv, p_inv, _ = _run_collect(
        "--source-kind",
        "shadow-jsonl",
        "--input",
        str(succ_log),
        "--split-at",
        "2026-12-05T00:00:00Z",
        "--summary-id",
        "ALSP-P3-1C",
        "--metric-name",
        "task_failure_rate",
        "--polarity",
        "lower_is_better",
        "--event-field",
        "success",
        "--positive-values",
        "false",
        "--negative-values",
        "true",
    )
    assert rc_inv == 0 and p_inv["ok"] is True
    assert abs(p_inv["summary"]["defect_escape_delta"]["baseline_rate"] - 0.50) <= 1e-9
    assert abs(p_inv["summary"]["defect_escape_delta"]["observed_rate"] - 0.10) <= 1e-9
    assert p_inv["outcome"]["status"] == "helped"

    # Aligned polarity: --event-field success + --polarity higher_is_better -> success rate 0.50 -> 0.90 (helped!)
    rc_hi, p_hi, _ = _run_collect(
        "--source-kind",
        "shadow-jsonl",
        "--input",
        str(succ_log),
        "--split-at",
        "2026-12-05T00:00:00Z",
        "--summary-id",
        "ALSP-P3-1D",
        "--metric-name",
        "task_success_rate",
        "--polarity",
        "higher_is_better",
        "--event-field",
        "success",
    )
    assert rc_hi == 0 and p_hi["ok"] is True
    assert abs(p_hi["summary"]["defect_escape_delta"]["baseline_rate"] - 0.50) <= 1e-9
    assert abs(p_hi["summary"]["defect_escape_delta"]["observed_rate"] - 0.90) <= 1e-9
    assert p_hi["outcome"]["status"] == "helped"

    # SQLite ambiguous outcome_col='success' with lower_is_better -> REJECTED without --positive-values
    db_path = tmp_path / "succ.sqlite"
    c = sqlite3.connect(str(db_path))
    c.execute("CREATE TABLE runs (ts TEXT, success INTEGER)")
    c.execute("INSERT INTO runs VALUES ('2026-12-01T00:00:00Z', 1)")
    c.execute("INSERT INTO runs VALUES ('2026-12-10T00:00:00Z', 1)")
    c.commit()
    c.close()
    rc_sql, p_sql, _ = _run_collect(
        "--source-kind",
        "sqlite-events",
        "--input",
        str(db_path),
        "--table",
        "runs",
        "--timestamp-col",
        "ts",
        "--outcome-col",
        "success",
        "--split-at",
        "2026-12-05T00:00:00Z",
        "--summary-id",
        "ALSP-P3-1SQL",
        "--metric-name",
        "fail_rate",
        "--polarity",
        "lower_is_better",
    )
    assert rc_sql == 1 and p_sql["ok"] is False and p_sql["rejected"] is True


def test_p3_2_two_file_shadow_distinct_and_ordered(tmp_path: Path):
    """P3-2: Two-file shadow-jsonl rejects identical/hardlinked files, reversed windows, and overlapping windows."""
    early_rows = _build_shadow_rows(
        start_dt=datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc),
        count=15,
        step_hours=12,  # ends 2026-11-27T00:00:00Z
        positive_count=6,
        style="b5_line",
    )
    late_rows = _build_shadow_rows(
        start_dt=datetime(2026, 12, 5, 0, 0, tzinfo=timezone.utc),
        count=20,
        step_hours=12,  # 2026-12-05 .. 2026-12-14T12:00:00Z
        positive_count=1,
        style="b5_line",
    )
    overlap_rows = _build_shadow_rows(
        start_dt=datetime(2026, 11, 25, 0, 0, tzinfo=timezone.utc),  # overlaps early_rows!
        count=20,
        step_hours=12,
        positive_count=1,
        style="b5_line",
    )
    adjacent_rows = _build_shadow_rows(
        start_dt=datetime(2026, 11, 27, 0, 0, tzinfo=timezone.utc),  # exact boundary == early end
        count=20,
        step_hours=12,
        positive_count=1,
        style="b5_line",
    )

    early_p = tmp_path / "early.jsonl"
    late_p = tmp_path / "late.jsonl"
    overlap_p = tmp_path / "overlap.jsonl"
    adjacent_p = tmp_path / "adjacent.jsonl"
    hardlink_p = tmp_path / "early_hardlink.jsonl"

    early_p.write_text("\n".join(json.dumps(r) for r in early_rows) + "\n", encoding="utf-8")
    late_p.write_text("\n".join(json.dumps(r) for r in late_rows) + "\n", encoding="utf-8")
    overlap_p.write_text("\n".join(json.dumps(r) for r in overlap_rows) + "\n", encoding="utf-8")
    adjacent_p.write_text("\n".join(json.dumps(r) for r in adjacent_rows) + "\n", encoding="utf-8")
    os.link(early_p, hardlink_p)

    # (a) Same file for both -> REJECTED
    rc_same, p_same, _ = _run_collect(
        "--source-kind",
        "shadow-jsonl",
        "--baseline-input",
        str(early_p),
        "--observed-input",
        str(early_p),
        "--summary-id",
        "ALSP-P3-2A",
        "--metric-name",
        "b5_unavailable_rate",
    )
    assert rc_same == 1 and p_same["ok"] is False and p_same["rejected"] is True

    # (b) Hardlink (same inode) -> REJECTED
    rc_hl, p_hl, _ = _run_collect(
        "--source-kind",
        "shadow-jsonl",
        "--baseline-input",
        str(early_p),
        "--observed-input",
        str(hardlink_p),
        "--summary-id",
        "ALSP-P3-2B",
        "--metric-name",
        "b5_unavailable_rate",
    )
    assert rc_hl == 1 and p_hl["ok"] is False and p_hl["rejected"] is True

    # (c) Reversed windows (baseline=late, observed=early) -> REJECTED
    rc_rev, p_rev, _ = _run_collect(
        "--source-kind",
        "shadow-jsonl",
        "--baseline-input",
        str(late_p),
        "--observed-input",
        str(early_p),
        "--summary-id",
        "ALSP-P3-2C",
        "--metric-name",
        "b5_unavailable_rate",
    )
    assert rc_rev == 1 and p_rev["ok"] is False and p_rev["rejected"] is True

    # (d) Overlapping windows -> REJECTED
    rc_ov, p_ov, _ = _run_collect(
        "--source-kind",
        "shadow-jsonl",
        "--baseline-input",
        str(early_p),
        "--observed-input",
        str(overlap_p),
        "--summary-id",
        "ALSP-P3-2D",
        "--metric-name",
        "b5_unavailable_rate",
    )
    assert rc_ov == 1 and p_ov["ok"] is False and p_ov["rejected"] is True

    # (e) Exact adjacent boundary (baseline_end == observed_start) -> ACCEPTED
    rc_adj, p_adj, _ = _run_collect(
        "--source-kind",
        "shadow-jsonl",
        "--baseline-input",
        str(early_p),
        "--observed-input",
        str(adjacent_p),
        "--summary-id",
        "ALSP-P3-2E",
        "--metric-name",
        "b5_unavailable_rate",
    )
    assert rc_adj == 0 and p_adj["ok"] is True and p_adj["outcome"]["status"] == "helped"


def test_p3_3_secret_tokens_redacted_in_error_output(tmp_path: Path):
    """P3-3: Untrusted secret-like values (e.g. ghp_... token in --event-field) NEVER appear in stdout or stderr."""
    secret_tok = "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6"
    log_path = tmp_path / "secret_event.jsonl"
    log_path.write_text(
        json.dumps({"ts": "2026-12-01T00:00:00Z", "custom_status": secret_tok}) + "\n"
        + json.dumps({"ts": "2026-12-10T00:00:00Z", "custom_status": "ok"}) + "\n",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [
            sys.executable,
            str(COLLECT_CLI),
            "--source-kind",
            "shadow-jsonl",
            "--input",
            str(log_path),
            "--split-at",
            "2026-12-05T00:00:00Z",
            "--summary-id",
            "ALSP-P3-3",
            "--metric-name",
            "custom_rate",
            "--polarity",
            "lower_is_better",
            "--event-field",
            "custom_status",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 1
    assert secret_tok not in proc.stdout
    assert secret_tok not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False and payload["rejected"] is True
    assert payload["boundary_violation"] is True

    # Also verify CLI argument error (argparse invalid choice) redacts secret token
    proc2 = subprocess.run(
        [
            sys.executable,
            str(COLLECT_CLI),
            "--source-kind",
            "metrics-json",
            "--polarity",
            secret_tok,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert proc2.returncode == 1
    assert secret_tok not in proc2.stdout
    assert secret_tok not in proc2.stderr
    assert json.loads(proc2.stdout)["rejected"] is True


def test_p3_4_min_effect_tiny_with_zero_delta_is_neutral(tmp_path: Path):
    """P3-4: --min-effect 1e-13 (and 0) with delta == 0 MUST classify 'neutral', NEVER 'helped' or 'regressed'."""
    for polarity in ("lower_is_better", "higher_is_better"):
        snap = {
            "summary_id": f"SNAP-P3-4-{polarity}",
            "metric_name": "escape_rate",
            "polarity": polarity,
            "baseline_rate": 0.20,
            "observed_rate": 0.20,
            "sample_size": 30,
            "coverage_rate": 1.0,
            "window_days": 14,
            "observed_at": "2026-12-19T00:00:00Z",
        }
        inp = tmp_path / f"zero_{polarity}.json"
        inp.write_text(json.dumps(snap), encoding="utf-8")

        for min_eff in ("1e-13", "0", "0.0"):
            rc, payload, _ = _run_collect(
                "--source-kind",
                "metrics-json",
                "--input",
                str(inp),
                "--min-effect",
                min_eff,
            )
            assert rc == 0 and payload["ok"] is True
            assert payload["outcome"]["status"] == "neutral", (
                f"Expected neutral for polarity={polarity}, min_effect={min_eff}, got {payload['outcome']['status']}"
            )


def test_p3_5_future_observed_at_rejected_and_now_override(tmp_path: Path):
    """P3-5: Future observed_at / end_utc beyond clock-skew allowance fails closed unless --now override is passed."""
    base = {
        "summary_id": "SNAP-P3-5",
        "metric_name": "escape_rate",
        "polarity": "lower_is_better",
        "baseline_rate": 0.25,
        "observed_rate": 0.05,
        "sample_size": 30,
        "coverage_rate": 1.0,
        "window_days": 14,
    }

    # (a) Far future observed_at 2099-01-01T00:00:00Z -> REJECTED
    inp_2099 = tmp_path / "future_2099.json"
    inp_2099.write_text(
        json.dumps(dict(base, observed_at="2099-01-01T00:00:00Z")),
        encoding="utf-8",
    )
    rc_2099, p_2099, _ = _run_collect("--source-kind", "metrics-json", "--input", str(inp_2099))
    assert rc_2099 == 1 and p_2099["ok"] is False and p_2099["rejected"] is True

    # (b) 10 minutes in the future (> 5 min clock-skew allowance) -> REJECTED
    now_utc = datetime.now(timezone.utc).replace(microsecond=0)
    plus_10m = (now_utc + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    inp_10m = tmp_path / "future_10m.json"
    inp_10m.write_text(json.dumps(dict(base, observed_at=plus_10m)), encoding="utf-8")
    rc_10m, p_10m, _ = _run_collect("--source-kind", "metrics-json", "--input", str(inp_10m))
    assert rc_10m == 1 and p_10m["ok"] is False and p_10m["rejected"] is True

    # (c) 2 minutes in the future (within 5 min clock-skew allowance) -> ACCEPTED
    plus_2m = (now_utc + timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    inp_2m = tmp_path / "future_2m.json"
    inp_2m.write_text(json.dumps(dict(base, observed_at=plus_2m)), encoding="utf-8")
    rc_2m, p_2m, _ = _run_collect("--source-kind", "metrics-json", "--input", str(inp_2m))
    assert rc_2m == 0 and p_2m["ok"] is True

    # (d) Deterministic offline test with explicit --now override -> ACCEPTED
    inp_2027 = tmp_path / "future_2027.json"
    inp_2027.write_text(
        json.dumps(dict(base, observed_at="2027-01-05T00:00:00Z")),
        encoding="utf-8",
    )
    rc_now, p_now, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(inp_2027),
        "--now",
        "2027-01-05T00:00:00Z",
    )
    assert rc_now == 0 and p_now["ok"] is True and p_now["outcome"]["status"] == "helped"


def test_p3_6_sqlite_toctou_swap_and_root_home_path_hygiene(tmp_path: Path, monkeypatch):
    """P3-6: SQLite TOCTOU inode swap during connect fails closed; root home path caught by hygiene."""
    mod = _load_collector_module()

    db_a = tmp_path / "db_a.sqlite"
    db_b = tmp_path / "db_b.sqlite"
    _create_events_db(db_a, [("2026-12-01T00:00:00Z", 0, "interflux")])
    _create_events_db(db_b, [("2026-12-01T00:00:00Z", 1, "interflux")])

    real_connect = sqlite3.connect
    swapped = {"done": False}

    def _swapping_connect(*args, **kwargs):
        conn = real_connect(*args, **kwargs)
        if not swapped["done"]:
            swapped["done"] = True
            # Simulate concurrent path swap of db_a -> db_b (different inode) during connect
            os.replace(db_b, db_a)
        return conn

    monkeypatch.setattr(mod.sqlite3, "connect", _swapping_connect)
    with pytest.raises(mod.HardRejectionError) as excinfo:
        mod._open_sqlite_immutable_ro(db_a, "--input")
    assert "TOCTOU" in str(excinfo.value)

    # Root home-path hygiene check (fragment-assembled so test source stays hygiene-clean)
    root_path_str = "/" + "ro" + "ot/.ssh/id_ed25519"
    snap_root = {
        "summary_id": "SNAP-P3-6-ROOT",
        "metric_name": "escape_rate",
        "polarity": "lower_is_better",
        "baseline_rate": 0.20,
        "observed_rate": 0.10,
        "sample_size": 30,
        "coverage_rate": 1.0,
        "window_days": 14,
        "observed_at": "2026-12-19T00:00:00Z",
        "selection_bias_notes": f"exported from {root_path_str}",
    }
    inp_root = tmp_path / "root_leak.json"
    inp_root.write_text(json.dumps(snap_root), encoding="utf-8")
    rc_root, p_root, _ = _run_collect("--source-kind", "metrics-json", "--input", str(inp_root))
    assert rc_root == 1 and p_root["ok"] is False and p_root["rejected"] is True
    assert p_root["boundary_violation"] is True

    # Non-home URL containing /api/root/ MUST NOT false-positive
    snap_ok = dict(
        snap_root,
        summary_id="SNAP-P3-6-OK",
        selection_bias_notes="aggregated from public endpoint /api/root/status",
    )
    inp_ok = tmp_path / "api_root_ok.json"
    inp_ok.write_text(json.dumps(snap_ok), encoding="utf-8")
    rc_ok, p_ok, _ = _run_collect("--source-kind", "metrics-json", "--input", str(inp_ok))
    assert rc_ok == 0 and p_ok["ok"] is True


# ---------------------------------------------------------------------------
# 9. Round 3 Opus Review Closure Tests (N1..N10)
# ---------------------------------------------------------------------------


def test_n1_undated_metrics_json_fails_closed(tmp_path: Path):
    """N1 (P2): Undated metrics-json with only window_days MUST fail closed under §5.1 (never fabricate 'now')."""
    undated = {
        "summary_id": "SNAP-N1-UNDATED",
        "metric_name": "post_merge_p1_escape_rate",
        "polarity": "lower_is_better",
        "baseline_rate": 0.30,
        "observed_rate": 0.05,
        "cohort_size": 40,
        "coverage_rate": 0.95,
        "missing_data_rate": 0.05,
        "window_days": 14,
    }
    inp = tmp_path / "undated.json"
    inp.write_text(json.dumps(undated), encoding="utf-8")
    out_sum = tmp_path / "no_out" / "sum.json"

    # (a) Undated with only window_days: 14 -> REJECTED
    rc1, p1, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(inp),
        "--out-summary",
        str(out_sum),
    )
    assert rc1 == 1 and p1["ok"] is False and p1["rejected"] is True
    assert any("undated" in e or "anchor" in e for e in p1["errors"])
    assert not out_sum.exists() and not out_sum.parent.exists()

    # (b) Even WITH --now clock override (not a window anchor!) -> STILL REJECTED
    rc2, p2, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(inp),
        "--now",
        "2026-12-20T00:00:00Z",
    )
    assert rc2 == 1 and p2["ok"] is False and p2["rejected"] is True

    # (c) Even WITH --apply-record -> STILL REJECTED (cannot spoof post-adoption window via now)
    rec_path, src_dir = _make_adopted_pollard_record(tmp_path / "rec", record_id="POLL-N1")
    out_rec = tmp_path / "rec_out.json"
    rc3, p3, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(inp),
        "--apply-record",
        str(rec_path),
        "--out-record",
        str(out_rec),
        "--sources-root",
        str(src_dir),
        "--brief-root",
        str(rec_path.parent),
    )
    assert rc3 == 1 and p3["ok"] is False and p3["rejected"] is True
    assert not out_rec.exists()

    # (d) Concrete CLI anchor (--observed-at) paired with window_days -> ACCEPTED
    rc4, p4, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(inp),
        "--observed-at",
        "2026-12-19T00:00:00Z",
    )
    assert rc4 == 0 and p4["ok"] is True
    assert p4["summary"]["alephspect_window"]["start_utc"] == "2026-12-05T00:00:00Z"
    assert p4["summary"]["alephspect_window"]["end_utc"] == "2026-12-19T00:00:00Z"

    # (e) Concrete JSON generated_at anchor paired with window_days -> ACCEPTED
    with_gen = dict(undated, generated_at="2026-12-19T00:00:00Z")
    inp_gen = tmp_path / "with_gen.json"
    inp_gen.write_text(json.dumps(with_gen), encoding="utf-8")
    rc5, p5, _ = _run_collect("--source-kind", "metrics-json", "--input", str(inp_gen))
    assert rc5 == 0 and p5["ok"] is True
    assert p5["summary"]["alephspect_window"]["start_utc"] == "2026-12-05T00:00:00Z"

    # (f) Concrete CLI --window-start + --window-end (no dates in JSON) -> ACCEPTED
    no_wd = dict(undated)
    no_wd.pop("window_days")
    inp_nowd = tmp_path / "no_wd.json"
    inp_nowd.write_text(json.dumps(no_wd), encoding="utf-8")
    rc6, p6, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(inp_nowd),
        "--window-start",
        "2026-12-05T00:00:00Z",
        "--window-end",
        "2026-12-19T00:00:00Z",
    )
    assert rc6 == 0 and p6["ok"] is True and p6["outcome"]["status"] == "helped"


def test_n2_missing_coverage_fails_closed_no_silent_default(tmp_path: Path):
    """N2 (P2): Omitted coverage/missing-rate without coverage counts MUST fail closed (never default to 1.0)."""
    base = {
        "summary_id": "SNAP-N2",
        "metric_name": "post_merge_p1_escape_rate",
        "polarity": "lower_is_better",
        "baseline_rate": 0.25,
        "observed_rate": 0.05,
        "window_days": 14,
        "observed_at": "2026-12-19T00:00:00Z",
    }

    # (a) expected_sessions: 100 / cohort_size: 100 / sample_size: 100 / cohort_size: 0 with rates only -> REJECTED
    for key, val in (
        ("expected_sessions", 100),
        ("cohort_size", 100),
        ("sample_size", 100),
        ("cohort_size", 0),
    ):
        snap = dict(base, **{key: val})
        inp = tmp_path / f"no_cov_{key}_{val}.json"
        inp.write_text(json.dumps(snap), encoding="utf-8")
        rc, payload, _ = _run_collect("--source-kind", "metrics-json", "--input", str(inp))
        assert rc == 1 and payload["ok"] is False and payload["rejected"] is True, payload
        assert any("coverage_rate" in e for e in payload["errors"]), payload["errors"]

    # (b) observed_events only (no expected_sessions/cohort_size, no missing_count, no explicit rate) -> REJECTED
    obs_only = {
        "summary_id": "SNAP-N2-OBSONLY",
        "metric_name": "escape_rate",
        "polarity": "lower_is_better",
        "baseline_count": 20,
        "baseline_events": 100,
        "observed_count": 4,
        "observed_events": 80,
        "window_days": 14,
        "observed_at": "2026-12-19T00:00:00Z",
    }
    inp_obs_only = tmp_path / "obs_only.json"
    inp_obs_only.write_text(json.dumps(obs_only), encoding="utf-8")
    rc_oo, p_oo, _ = _run_collect("--source-kind", "metrics-json", "--input", str(inp_obs_only))
    assert rc_oo == 1 and p_oo["ok"] is False and p_oo["rejected"] is True

    # (c) Valid alternatives: coverage_rate, missing_data_rate, observed+expected, observed+missing
    valid_cases = [
        ("cov_only", dict(base, cohort_size=100, coverage_rate=0.90), 0.90, 0.10, "helped"),
        ("miss_only", dict(base, cohort_size=100, missing_data_rate=0.10), 0.90, 0.10, "helped"),
        (
            "obs_and_exp",
            dict(base, observed_sessions=90, expected_sessions=100),
            0.90,
            0.10,
            "helped",
        ),
        (
            "obs_and_miss",
            dict(base, observed_sessions=90, missing_sessions=10),
            0.90,
            0.10,
            "helped",
        ),
        (
            "zero_obs_and_zero_exp",
            dict(base, observed_sessions=0, expected_sessions=0),
            0.0,
            0.0,
            "inconclusive",
        ),
    ]
    for name, snap, exp_cov, exp_miss, exp_status in valid_cases:
        inp = tmp_path / f"valid_{name}.json"
        inp.write_text(json.dumps(snap), encoding="utf-8")
        rc, payload, _ = _run_collect("--source-kind", "metrics-json", "--input", str(inp))
        assert rc == 0 and payload["ok"] is True, (name, payload)
        assert abs(payload["summary"]["coverage_rate"] - exp_cov) <= 1e-9
        assert abs(payload["summary"]["missing_data_rate"] - exp_miss) <= 1e-9
        assert payload["outcome"]["status"] == exp_status


@pytest.mark.parametrize("field_name", ["success", "is_success", "completed", "resolved", "ok", "passed", "succeeded"])
@pytest.mark.parametrize("pos_val", ["true", "1", True, 1])
def test_n3_ambiguous_fields_rejected_for_strings_text_bools_and_ints(
    tmp_path: Path, field_name: str, pos_val
):
    """N3 (P3): Ambiguous positive fields with lower_is_better fail closed across strings, SQLite TEXT, bools, and ints."""
    log_path = tmp_path / f"{field_name}_{type(pos_val).__name__}.jsonl"
    neg_val = "false" if pos_val == "true" else ("0" if pos_val == "1" else (False if isinstance(pos_val, bool) else 0))
    rows = [
        {"ts": "2026-12-01T00:00:00Z", field_name: pos_val},
        {"ts": "2026-12-10T00:00:00Z", field_name: neg_val},
    ]
    log_path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    rc, payload, _ = _run_collect(
        "--source-kind",
        "shadow-jsonl",
        "--input",
        str(log_path),
        "--split-at",
        "2026-12-05T00:00:00Z",
        "--summary-id",
        "ALSP-N3-SH",
        "--metric-name",
        "failure_rate",
        "--polarity",
        "lower_is_better",
        "--event-field",
        field_name,
    )
    assert rc == 1 and payload["ok"] is False and payload["rejected"] is True
    assert any("ambiguous field" in e for e in payload["errors"])


def test_n3_sqlite_text_ambiguity_and_unknown_tokens_without_negative_values(tmp_path: Path):
    """N3 (P3): SQLite TEXT 'true'/'1' on ambiguous fields fails closed; unknown tokens under --positive-values fail closed."""
    # (a) SQLite TEXT column 'is_success' containing 'true'/'1' with lower_is_better -> REJECTED
    db_path = tmp_path / "text_ambig.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE runs (ts TEXT, is_success TEXT)")
    conn.execute("INSERT INTO runs VALUES ('2026-12-01T00:00:00Z', 'true')")
    conn.execute("INSERT INTO runs VALUES ('2026-12-10T00:00:00Z', '1')")
    conn.commit()
    conn.close()

    rc_sql, p_sql, _ = _run_collect(
        "--source-kind",
        "sqlite-events",
        "--input",
        str(db_path),
        "--table",
        "runs",
        "--timestamp-col",
        "ts",
        "--outcome-col",
        "is_success",
        "--split-at",
        "2026-12-05T00:00:00Z",
        "--summary-id",
        "ALSP-N3-SQL",
        "--metric-name",
        "fail_rate",
        "--polarity",
        "lower_is_better",
    )
    assert rc_sql == 1 and p_sql["ok"] is False and p_sql["rejected"] is True
    assert any("ambiguous field" in e for e in p_sql["errors"])

    # (b) --positive-values PASS without --negative-values: 'FAIL' or 'TYPO' MUST fail closed (never count as negative!)
    tok_rows = []
    b0 = datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc)
    for i in range(12):
        tok_rows.append(
            {
                "ts": (b0 + timedelta(hours=12 * i)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "verdict": "PASS" if i < 6 else "TYPO_UNRECOGNIZED",
            }
        )
    o0 = datetime(2026, 12, 5, 0, 0, tzinfo=timezone.utc)
    for i in range(16):
        tok_rows.append(
            {
                "ts": (o0 + timedelta(hours=12 * i)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "verdict": "PASS" if i < 14 else "FAIL",
            }
        )
    tok_log = tmp_path / "unknown_tok.jsonl"
    tok_log.write_text("\n".join(json.dumps(r) for r in tok_rows) + "\n", encoding="utf-8")

    rc_unk, p_unk, _ = _run_collect(
        "--source-kind",
        "shadow-jsonl",
        "--input",
        str(tok_log),
        "--split-at",
        "2026-12-05T00:00:00Z",
        "--summary-id",
        "ALSP-N3-UNK",
        "--metric-name",
        "verified_rate",
        "--polarity",
        "higher_is_better",
        "--event-field",
        "verdict",
        "--event-positive-values",
        "PASS",
    )
    assert rc_unk == 1 and p_unk["ok"] is False and p_unk["rejected"] is True

    # (c) Boolean --positive-values false (without --negative-values): accepts 'true', rejects 'garbage'
    bool_bad = tmp_path / "bool_bad.jsonl"
    bool_bad.write_text(
        json.dumps({"ts": "2026-12-01T00:00:00Z", "completed": "false"}) + "\n"
        + json.dumps({"ts": "2026-12-10T00:00:00Z", "completed": "garbage"}) + "\n",
        encoding="utf-8",
    )
    rc_bb, p_bb, _ = _run_collect(
        "--source-kind",
        "shadow-jsonl",
        "--input",
        str(bool_bad),
        "--split-at",
        "2026-12-05T00:00:00Z",
        "--summary-id",
        "ALSP-N3-BB",
        "--metric-name",
        "incomplete_rate",
        "--polarity",
        "lower_is_better",
        "--event-field",
        "completed",
        "--positive-values",
        "false",
    )
    assert rc_bb == 1 and p_bb["ok"] is False and p_bb["rejected"] is True

    # (d) Valid boolean complement + explicit --event-negative-values alias + disjoint check
    good_rows = []
    for i in range(12):
        good_rows.append(
            {
                "ts": (b0 + timedelta(hours=12 * i)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "completed": "false" if i < 6 else "true",
            }
        )
    for i in range(16):
        good_rows.append(
            {
                "ts": (o0 + timedelta(hours=12 * i)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "completed": "false" if i < 2 else "true",
            }
        )
    good_log = tmp_path / "bool_good.jsonl"
    good_log.write_text("\n".join(json.dumps(r) for r in good_rows) + "\n", encoding="utf-8")

    rc_ok, p_ok, _ = _run_collect(
        "--source-kind",
        "shadow-jsonl",
        "--input",
        str(good_log),
        "--split-at",
        "2026-12-05T00:00:00Z",
        "--summary-id",
        "ALSP-N3-OK",
        "--metric-name",
        "incomplete_rate",
        "--polarity",
        "lower_is_better",
        "--event-field",
        "completed",
        "--event-positive-values",
        "false",
        "--event-negative-values",
        "true",
    )
    assert rc_ok == 0 and p_ok["ok"] is True and p_ok["outcome"]["status"] == "helped"

    # Overlapping --positive-values and --negative-values -> REJECTED
    rc_ov, p_ov, _ = _run_collect(
        "--source-kind",
        "shadow-jsonl",
        "--input",
        str(good_log),
        "--split-at",
        "2026-12-05T00:00:00Z",
        "--summary-id",
        "ALSP-N3-OV",
        "--metric-name",
        "incomplete_rate",
        "--polarity",
        "lower_is_better",
        "--event-field",
        "completed",
        "--positive-values",
        "false",
        "--negative-values",
        "false",
    )
    assert rc_ov == 1 and p_ov["rejected"] is True


def test_n4_force_overwrite_out_summary_rollback_on_record_commit_failure(
    tmp_path: Path, monkeypatch, capsys
):
    """N4 (P3): --force overwriting existing --out-summary MUST restore prior bytes & mode if record commit fails."""
    mod = _load_collector_module()
    rec_path, src_dir = _make_adopted_pollard_record(tmp_path / "rec", record_id="POLL-N4")
    snap = {
        "summary_id": "SNAP-N4",
        "metric_name": "escape_rate",
        "polarity": "lower_is_better",
        "baseline_rate": 0.25,
        "observed_rate": 0.05,
        "cohort_size": 30,
        "coverage_rate": 1.0,
        "window_days": 10,
        "observed_at": "2026-12-19T00:00:00Z",
    }
    inp = tmp_path / "snap.json"
    inp.write_text(json.dumps(snap), encoding="utf-8")

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    out_sum = out_dir / "existing_summary.json"
    original_bytes = b'{"sentinel": "original-summary-content-v0"}\n'
    out_sum.write_bytes(original_bytes)
    os.chmod(out_sum, 0o640)
    out_rec = out_dir / "record_next.json"

    real_replace = os.replace
    calls = {"count": 0}

    def _failing_on_record_replace(src, dst):
        calls["count"] += 1
        if Path(dst) == out_rec:
            raise OSError("simulated record commit failure")
        return real_replace(src, dst)

    monkeypatch.setattr(mod.os, "replace", _failing_on_record_replace)
    rc = mod.main(
        [
            "--source-kind",
            "metrics-json",
            "--input",
            str(inp),
            "--out-summary",
            str(out_sum),
            "--force",
            "--apply-record",
            str(rec_path),
            "--out-record",
            str(out_rec),
            "--sources-root",
            str(src_dir),
            "--brief-root",
            str(rec_path.parent),
        ]
    )
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert rc == 1 and payload["ok"] is False and payload["rejected"] is True
    assert calls["count"] >= 3  # summary commit -> failed record commit -> atomic backup restore
    assert out_sum.read_bytes() == original_bytes
    assert stat.S_IMODE(out_sum.stat().st_mode) == 0o640
    assert not out_rec.exists()
    # Zero residual .tmp or .bak files left behind in out_dir
    assert sorted(p.name for p in out_dir.iterdir()) == ["existing_summary.json"]


def test_n5_long_secrets_r1_email_boundaries_and_linear_redos_benchmark(tmp_path: Path):
    """N5 (P3): 300-char+ secrets caught & redacted everywhere, R1 email boundaries restored, <0.1s on 100k inputs."""
    mod = _load_collector_module()

    long_ghp = "gh" + "p_" + ("A1b2C3d4E5" * 30)  # 304 chars
    long_sk_ant = "sk-" + "an" + "t-" + ("Z9y8X7w6V5" * 30)  # 307 chars
    long_pat = "github_" + "pat_" + ("K1l2M3n4O5" * 30)  # 311 chars
    long_xox = "xo" + "xb-" + ("12345-abcde-" * 20)  # 245 chars
    long_stripe = "sk_" + "li" + "ve_" + ("Q1w2E3r4T5" * 25)  # 258 chars
    long_bearer = "Bearer " + ("B1c2D3e4F5" * 60)  # 607 chars

    for tok in (long_ghp, long_sk_ant, long_pat, long_xox, long_stripe, long_bearer):
        errs: list[str] = []
        assert mod._scan_text_for_hygiene(f"prefix {tok} suffix", "field", errs) is True, tok[:16]
        redacted = mod._redact_error_text(f"err: {tok} tail")
        assert tok not in redacted
        assert tok[10:60] not in redacted
        assert "[REDACTED_SECRET]" in redacted

    # (a) 300-char ghp_ & sk-ant- in payload rejected as boundary violation & NEVER echoed
    for label, tok in (("ghp", long_ghp), ("sk_ant", long_sk_ant)):
        snap = {
            "summary_id": f"SNAP-N5-{label}",
            "metric_name": "escape_rate",
            "polarity": "lower_is_better",
            "baseline_rate": 0.20,
            "observed_rate": 0.10,
            "cohort_size": 30,
            "coverage_rate": 1.0,
            "window_days": 14,
            "observed_at": "2026-12-19T00:00:00Z",
            "selection_bias_notes": f"leaked {tok}",
        }
        inp = tmp_path / f"payload_{label}.json"
        inp.write_text(json.dumps(snap), encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, str(COLLECT_CLI), "--source-kind", "metrics-json", "--input", str(inp)],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        assert proc.returncode == 1
        assert tok not in proc.stdout and tok not in proc.stderr
        assert tok[10:60] not in proc.stdout and tok[10:60] not in proc.stderr
        p = json.loads(proc.stdout)
        assert p["rejected"] is True and p["boundary_violation"] is True

        # (b) 300-char ghp_ & sk-ant- inside nonexistent --input path MUST be redacted in error JSON!
        bad_path = tmp_path / f"{tok}" / "missing.json"
        proc_p = subprocess.run(
            [sys.executable, str(COLLECT_CLI), "--source-kind", "metrics-json", "--input", str(bad_path)],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        assert proc_p.returncode == 1
        assert tok not in proc_p.stdout and tok not in proc_p.stderr
        assert tok[10:60] not in proc_p.stdout and tok[10:60] not in proc_p.stderr
        assert "[REDACTED_SECRET]" in proc_p.stdout

    # (c) R1 email boundaries: al@example.com-ops, al@example.com-, al@example.com.1 ALL caught & redacted
    r1_emails = [
        "al" + "@" + "example.com-ops",
        "al" + "@" + "example.com-",
        "al" + "@" + "example.com.1",
        "al" + "@" + "example.co.uk",
    ]
    for sample in r1_emails:
        assert mod._contains_email(sample) is True, sample
        red = mod._redact_emails(sample)
        assert ("al" + "@" + "example.com") not in red and "[REDACTED_EMAIL]" in red

        snap_e = {
            "summary_id": "SNAP-N5-EMAIL",
            "metric_name": "escape_rate",
            "polarity": "lower_is_better",
            "baseline_rate": 0.20,
            "observed_rate": 0.10,
            "cohort_size": 30,
            "coverage_rate": 1.0,
            "window_days": 14,
            "observed_at": "2026-12-19T00:00:00Z",
            "selection_bias_notes": f"owner {sample}",
        }
        inp_e = tmp_path / f"email_{abs(hash(sample))}.json"
        inp_e.write_text(json.dumps(snap_e), encoding="utf-8")
        rc_e, p_e, _ = _run_collect("--source-kind", "metrics-json", "--input", str(inp_e))
        assert rc_e == 1 and p_e["rejected"] is True and p_e["boundary_violation"] is True

    # Negative email boundaries remain false
    for non_email in (
        "a" + "@" + "b.com_x",
        "a" + "@" + "b.com1",
        "source" + "@" + "L1-L3",
        "v1.0" + "@" + "2026-12-19T00:00:00Z",
        "foo" + "@" + ".com",
        "foo" + "@" + "bar.123",
    ):
        assert mod._contains_email(non_email) is False, non_email

    # (d) 100,000-char ReDoS timing benchmark (< 0.1s each across email & secret patterns)
    adversarial_100k = [
        ("dots_100k", ("a.a." * 25_000) + "!"),
        ("at_mid_100k", ("a" * 50_000) + "@" + ("b" * 50_000)),
        ("at_dots_100k", ("a" * 50_000) + "@" + ("b." * 25_000)),
        ("many_at_100k", "a@" * 50_000),
        ("dots_and_at_100k", "a.b@" * 25_000),
        ("xoxb_100k", ("xo" + "xb-") * 20_000 + "-"),
        ("ghp_short_100k", ("gh" + "p_abc ") * 12_500),
        ("sk_ant_hyphens_100k", ("sk-" + "an" + "t-") + ("-" * 100_000)),
        ("begin_100k", "-----BEGIN " * 10_000),
        ("bearer_spaces_100k", "Bearer" + (" " * 100_000) + "!"),
    ]
    for name, sample in adversarial_100k:
        errs = []
        t0 = time.perf_counter()
        mod._scan_text_for_hygiene(sample, name, errs)
        elapsed = time.perf_counter() - t0
        assert elapsed < 0.1, f"ReDoS benchmark failed for {name}: {elapsed:.4f}s >= 0.1s"


def test_n6_out_record_collision_with_inputs_refused_even_with_force(tmp_path: Path):
    """N6 (P3): --out-record colliding (path OR inode) with --input/--baseline-input/--observed-input fails even with --force."""
    rec_path, src_dir = _make_adopted_pollard_record(tmp_path / "rec", record_id="POLL-N6")

    # (a) metrics-json --out-record == --input AND hardlink to --input (with --force)
    snap = {
        "summary_id": "SNAP-N6",
        "metric_name": "escape_rate",
        "polarity": "lower_is_better",
        "baseline_rate": 0.25,
        "observed_rate": 0.05,
        "cohort_size": 30,
        "coverage_rate": 1.0,
        "window_days": 10,
        "observed_at": "2026-12-19T00:00:00Z",
    }
    inp = tmp_path / "metrics.json"
    inp.write_text(json.dumps(snap), encoding="utf-8")
    inp_bytes = inp.read_bytes()
    inp_hardlink = tmp_path / "metrics_hl.json"
    os.link(inp, inp_hardlink)

    for target in (inp, inp_hardlink):
        rc, p, _ = _run_collect(
            "--source-kind",
            "metrics-json",
            "--input",
            str(inp),
            "--apply-record",
            str(rec_path),
            "--out-record",
            str(target),
            "--force",
            "--sources-root",
            str(src_dir),
            "--brief-root",
            str(rec_path.parent),
        )
        assert rc == 1 and p["ok"] is False and p["rejected"] is True
        assert inp.read_bytes() == inp_bytes

    # (b) two-file shadow-jsonl: --out-record colliding with --baseline-input / --observed-input (+ hardlinks)
    base_rows = _build_shadow_rows(
        start_dt=datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc),
        count=15,
        step_hours=12,
        positive_count=6,
        style="b5_line",
    )
    obs_rows = _build_shadow_rows(
        start_dt=datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc),
        count=20,
        step_hours=12,
        positive_count=1,
        style="b5_line",
    )
    b_path = tmp_path / "base.jsonl"
    o_path = tmp_path / "obs.jsonl"
    b_path.write_text("\n".join(json.dumps(r) for r in base_rows) + "\n", encoding="utf-8")
    o_path.write_text("\n".join(json.dumps(r) for r in obs_rows) + "\n", encoding="utf-8")
    b_bytes = b_path.read_bytes()
    o_bytes = o_path.read_bytes()
    b_hl = tmp_path / "base_hl.jsonl"
    o_hl = tmp_path / "obs_hl.jsonl"
    os.link(b_path, b_hl)
    os.link(o_path, o_hl)

    for target in (b_path, b_hl, o_path, o_hl):
        rc, p, _ = _run_collect(
            "--source-kind",
            "shadow-jsonl",
            "--baseline-input",
            str(b_path),
            "--observed-input",
            str(o_path),
            "--summary-id",
            "ALSP-N6",
            "--metric-name",
            "b5_unavailable_rate",
            "--apply-record",
            str(rec_path),
            "--out-record",
            str(target),
            "--force",
            "--sources-root",
            str(src_dir),
            "--brief-root",
            str(rec_path.parent),
        )
        assert rc == 1 and p["ok"] is False and p["rejected"] is True
        assert b_path.read_bytes() == b_bytes
        assert o_path.read_bytes() == o_bytes

    # (c) --out-record hardlinked to --apply-record without --in-place -> REJECTED even with --force
    rec_hl = tmp_path / "rec_hl.json"
    os.link(rec_path, rec_hl)
    rc_rhl, p_rhl, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(inp),
        "--apply-record",
        str(rec_path),
        "--out-record",
        str(rec_hl),
        "--force",
    )
    assert rc_rhl == 1 and p_rhl["rejected"] is True


def test_n7_in_place_concurrent_edit_rejected_and_rolls_back_out_summary(
    tmp_path: Path, monkeypatch, capsys
):
    """N7 (P3): Concurrent edit to --apply-record during --in-place fails closed and rolls back --out-summary."""
    mod = _load_collector_module()
    snap = {
        "summary_id": "SNAP-N7",
        "metric_name": "escape_rate",
        "polarity": "lower_is_better",
        "baseline_rate": 0.25,
        "observed_rate": 0.05,
        "cohort_size": 30,
        "coverage_rate": 1.0,
        "window_days": 10,
        "observed_at": "2026-12-19T00:00:00Z",
    }
    inp = tmp_path / "snap.json"
    inp.write_text(json.dumps(snap), encoding="utf-8")

    # Case A: Concurrent edit injected right AFTER --out-summary commit, immediately before record replace
    rec_path_a, src_dir_a = _make_adopted_pollard_record(tmp_path / "case_a", record_id="POLL-N7-A")
    out_sum_a = tmp_path / "case_a" / "summary.json"
    orig_sum_bytes = b'{"prior": "must-be-restored"}\n'
    out_sum_a.write_bytes(orig_sum_bytes)
    os.chmod(out_sum_a, 0o600)

    real_replace = os.replace
    concurrent_marker = b"\n"  # trailing newline edit by concurrent writer
    mutated = {"done": False}

    def _mutate_record_after_summary_replace(src, dst):
        res = real_replace(src, dst)
        if Path(dst) == out_sum_a and not mutated["done"]:
            mutated["done"] = True
            # Simulate concurrent edit to --apply-record between summary commit and record commit!
            rec_path_a.write_bytes(rec_path_a.read_bytes() + concurrent_marker)
        return res

    rec_before_a = rec_path_a.read_bytes()
    monkeypatch.setattr(mod.os, "replace", _mutate_record_after_summary_replace)
    rc_a = mod.main(
        [
            "--source-kind",
            "metrics-json",
            "--input",
            str(inp),
            "--out-summary",
            str(out_sum_a),
            "--force",
            "--apply-record",
            str(rec_path_a),
            "--in-place",
            "--sources-root",
            str(src_dir_a),
            "--brief-root",
            str(rec_path_a.parent),
        ]
    )
    payload_a = json.loads(capsys.readouterr().out)
    assert rc_a == 1 and payload_a["ok"] is False and payload_a["rejected"] is True
    assert any("concurrent modification" in e for e in payload_a["errors"])
    # Concurrent edit in --apply-record MUST be preserved (no lost update!)
    assert rec_path_a.read_bytes() == rec_before_a + concurrent_marker
    # --out-summary MUST be rolled back to exact original bytes & mode!
    assert out_sum_a.read_bytes() == orig_sum_bytes
    assert stat.S_IMODE(out_sum_a.stat().st_mode) == 0o600

    # Case B: Concurrent edit during pollard_validate.py with brand-new --out-summary -> fails closed, summary absent
    monkeypatch.setattr(mod.os, "replace", real_replace)
    rec_path_b, src_dir_b = _make_adopted_pollard_record(tmp_path / "case_b", record_id="POLL-N7-B")
    out_sum_b = tmp_path / "case_b" / "new_dir" / "summary.json"
    rec_before_b = rec_path_b.read_bytes()
    real_run_sub = mod._run_subprocess_json

    def _mutate_during_validate(cmd, label):
        res = real_run_sub(cmd, label)
        if "pollard_validate.py" in label:
            rec_path_b.write_bytes(rec_path_b.read_bytes() + concurrent_marker)
        return res

    monkeypatch.setattr(mod, "_run_subprocess_json", _mutate_during_validate)
    rc_b = mod.main(
        [
            "--source-kind",
            "metrics-json",
            "--input",
            str(inp),
            "--out-summary",
            str(out_sum_b),
            "--apply-record",
            str(rec_path_b),
            "--in-place",
            "--sources-root",
            str(src_dir_b),
            "--brief-root",
            str(rec_path_b.parent),
        ]
    )
    payload_b = json.loads(capsys.readouterr().out)
    assert rc_b == 1 and payload_b["ok"] is False and payload_b["rejected"] is True
    assert any("concurrent modification" in e for e in payload_b["errors"])
    assert rec_path_b.read_bytes() == rec_before_b + concurrent_marker
    assert not out_sum_b.exists() and not out_sum_b.parent.exists()


def test_n8_conflicting_and_unsupported_window_flags_rejected(tmp_path: Path):
    """N8 (P3): Conflicting --window-start/--window-end against JSON window and --split-at/--baseline-end in 2-file shadow fail closed."""
    # (a) metrics-json with alephspect_window + conflicting CLI --window-start / --window-end / --window-id
    snap_win = {
        "summary_id": "SNAP-N8",
        "metric_name": "escape_rate",
        "polarity": "lower_is_better",
        "baseline_rate": 0.25,
        "observed_rate": 0.05,
        "cohort_size": 30,
        "coverage_rate": 1.0,
        "alephspect_window": {
            "window_id": "2026-W51",
            "start_utc": "2026-12-05T00:00:00Z",
            "end_utc": "2026-12-19T00:00:00Z",
        },
        "observed_at": "2026-12-19T00:00:00Z",
    }
    inp_win = tmp_path / "with_win.json"
    inp_win.write_text(json.dumps(snap_win), encoding="utf-8")

    for bad_args in (
        ["--window-start", "2026-12-06T00:00:00Z"],
        ["--window-end", "2026-12-18T00:00:00Z"],
        ["--window-id", "DIFFERENT-WID"],
        ["--split-at", "2026-12-05T00:00:00Z"],
        ["--baseline-end", "2026-12-05T00:00:00Z"],
    ):
        rc, p, _ = _run_collect("--source-kind", "metrics-json", "--input", str(inp_win), *bad_args)
        assert rc == 1 and p["ok"] is False and p["rejected"] is True, (bad_args, p)

    # Matching CLI --window-start/--window-end -> ACCEPTED
    rc_match, p_match, _ = _run_collect(
        "--source-kind",
        "metrics-json",
        "--input",
        str(inp_win),
        "--window-start",
        "2026-12-05T00:00:00Z",
        "--window-end",
        "2026-12-19T00:00:00Z",
    )
    assert rc_match == 0 and p_match["ok"] is True

    # (b) feedback-summary with conflicting --window-start -> REJECTED
    ex = _extract_spec_s7_example()
    ex_file = tmp_path / "ex.json"
    ex_file.write_text(json.dumps(ex), encoding="utf-8")
    rc_fb, p_fb, _ = _run_collect(
        "--source-kind",
        "feedback-summary",
        "--input",
        str(ex_file),
        "--window-start",
        "2026-12-10T00:00:00Z",
    )
    assert rc_fb == 1 and p_fb["rejected"] is True

    # (c) Two-file shadow-jsonl with --split-at or --baseline-end -> REJECTED
    base_rows = _build_shadow_rows(
        start_dt=datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc),
        count=15,
        step_hours=12,
        positive_count=6,
        style="b5_line",
    )
    obs_rows = _build_shadow_rows(
        start_dt=datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc),
        count=20,
        step_hours=12,
        positive_count=1,
        style="b5_line",
    )
    b_path = tmp_path / "base.jsonl"
    o_path = tmp_path / "obs.jsonl"
    b_path.write_text("\n".join(json.dumps(r) for r in base_rows) + "\n", encoding="utf-8")
    o_path.write_text("\n".join(json.dumps(r) for r in obs_rows) + "\n", encoding="utf-8")

    for bad_flag, bad_val in (
        ("--split-at", "2026-12-05T00:00:00Z"),
        ("--baseline-end", "2026-12-05T00:00:00Z"),
    ):
        rc_s, p_s, _ = _run_collect(
            "--source-kind",
            "shadow-jsonl",
            "--baseline-input",
            str(b_path),
            "--observed-input",
            str(o_path),
            "--summary-id",
            "ALSP-N8-2F",
            "--metric-name",
            "b5_unavailable_rate",
            bad_flag,
            bad_val,
        )
        assert rc_s == 1 and p_s["ok"] is False and p_s["rejected"] is True, (bad_flag, p_s)


def test_n9_sqlite_hardlinked_db_rejected(tmp_path: Path):
    """N9 (P3): Hardlinked SQLite DB (st_nlink > 1) MUST fail closed before immutable=1 open."""
    dir_a = tmp_path / "dir_a"
    dir_b = tmp_path / "dir_b"
    dir_a.mkdir()
    dir_b.mkdir()
    orig_db = dir_a / "events.sqlite"
    sibling_link = dir_b / "events_link.sqlite"

    rows: list[tuple] = []
    b0 = datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc)
    for i in range(15):
        rows.append(((b0 + timedelta(hours=12 * i)).strftime("%Y-%m-%dT%H:%M:%SZ"), 1 if i < 6 else 0, "interflux"))
    o0 = datetime(2026, 12, 5, 0, 0, tzinfo=timezone.utc)
    for i in range(20):
        rows.append(((o0 + timedelta(hours=12 * i)).strftime("%Y-%m-%dT%H:%M:%SZ"), 1 if i < 1 else 0, "interflux"))
    _create_events_db(orig_db, rows, wal=False)

    # Create hardlink in a different directory (no -wal beside sibling_link even if orig_db had one!)
    os.link(orig_db, sibling_link)
    assert os.lstat(sibling_link).st_nlink == 2

    rc_hl, p_hl, _ = _run_collect(
        "--source-kind",
        "sqlite-events",
        "--input",
        str(sibling_link),
        "--table",
        "telemetry_events",
        "--timestamp-col",
        "event_ts",
        "--outcome-col",
        "defect_escaped",
        "--split-at",
        "2026-12-05T00:00:00Z",
        "--summary-id",
        "ALSP-N9-HL",
        "--metric-name",
        "escape_rate",
        "--polarity",
        "lower_is_better",
    )
    assert rc_hl == 1 and p_hl["ok"] is False and p_hl["rejected"] is True
    assert any("hardlinked" in e or "st_nlink" in e for e in p_hl["errors"])

    # Unlink the extra hardlink -> st_nlink == 1 -> ACCEPTED
    orig_db.unlink()
    assert os.lstat(sibling_link).st_nlink == 1
    rc_ok, p_ok, _ = _run_collect(
        "--source-kind",
        "sqlite-events",
        "--input",
        str(sibling_link),
        "--table",
        "telemetry_events",
        "--timestamp-col",
        "event_ts",
        "--outcome-col",
        "defect_escaped",
        "--split-at",
        "2026-12-05T00:00:00Z",
        "--summary-id",
        "ALSP-N9-OK",
        "--metric-name",
        "escape_rate",
        "--polarity",
        "lower_is_better",
    )
    assert rc_ok == 0 and p_ok["ok"] is True and p_ok["outcome"]["status"] == "helped"


def test_n10_bounded_error_list_on_100k_bad_rows(tmp_path: Path):
    """N10 (P3): 100,000 bad rows emit compact structured JSON (< 32 KB) with capped errors + error_count."""
    bad_line = '{"ts":"not-a-timestamp","available":true}\n'
    big_log = tmp_path / "bad_100k.jsonl"
    big_log.write_text(bad_line * 100_000, encoding="utf-8")

    proc = subprocess.run(
        [
            sys.executable,
            str(COLLECT_CLI),
            "--source-kind",
            "shadow-jsonl",
            "--input",
            str(big_log),
            "--split-at",
            "2026-12-05T00:00:00Z",
            "--summary-id",
            "ALSP-N10-100K",
            "--metric-name",
            "b5_unavailable_rate",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 1
    assert "Traceback (most recent call last)" not in proc.stderr
    assert len(proc.stdout.encode("utf-8")) < 32 * 1024
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False and payload["rejected"] is True
    assert payload["error_count"] == 100_000
    assert len(payload["errors"]) == 51
    assert payload["errors"][-1] == "... and 99950 more errors (total 100000)"

    # Also verify a late boundary violation (after error #50) still surfaces in both flag & capped errors!
    late_bv_lines = [bad_line] * 60 + ['{"ts":"bad","available":true,"raw_prompts":["secret"]}\n']
    late_log = tmp_path / "late_bv.jsonl"
    late_log.write_text("".join(late_bv_lines), encoding="utf-8")
    rc_bv, p_bv, _ = _run_collect(
        "--source-kind",
        "shadow-jsonl",
        "--input",
        str(late_log),
        "--split-at",
        "2026-12-05T00:00:00Z",
        "--summary-id",
        "ALSP-N10-BV",
        "--metric-name",
        "b5_unavailable_rate",
    )
    assert rc_bv == 1 and p_bv["rejected"] is True and p_bv["boundary_violation"] is True
    assert p_bv["error_count"] == 62
    assert len(p_bv["errors"]) == 51
    assert any("boundary violation" in e for e in p_bv["errors"])


# ---------------------------------------------------------------------------
# 10. Executable Permissions, Stdlib-Only Imports, and Public Hygiene
# ---------------------------------------------------------------------------


def test_outcome_collector_is_stdlib_only_executable_and_clean():
    mode = stat.S_IMODE(COLLECT_CLI.stat().st_mode)
    assert mode & stat.S_IXUSR, f"scripts/pollard_outcome_collect.py must be executable (got {oct(mode)})"
    assert mode & stat.S_IROTH, f"scripts/pollard_outcome_collect.py must be world-readable (got {oct(mode)})"

    raw = COLLECT_CLI.read_bytes()
    assert raw.endswith(b"\n"), "scripts/pollard_outcome_collect.py missing trailing newline"

    tree = ast.parse(raw.decode("utf-8"))
    stdlib = set(sys.stdlib_module_names) | {"pollard_validate"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".", 1)[0]
                assert top in stdlib, f"non-stdlib import: {alias.name}"
        elif isinstance(node, ast.ImportFrom) and node.module:
            top = node.module.split(".", 1)[0]
            assert top in stdlib, f"non-stdlib import: {node.module}"


@pytest.mark.parametrize("label", sorted(HYGIENE_PATTERNS))
def test_collector_and_tests_public_hygiene(label: str):
    pattern = HYGIENE_PATTERNS[label]
    offenders: list[str] = []
    for path in (COLLECT_CLI, Path(__file__).resolve()):
        raw = path.read_bytes()
        assert raw.endswith(b"\n"), f"{path.name} missing trailing newline"
        for lineno, line in enumerate(raw.decode("utf-8").splitlines(), 1):
            if pattern.search(line):
                offenders.append(f"{path.name}:{lineno}")
    assert not offenders, f"{label} matched in public files: {offenders}"
