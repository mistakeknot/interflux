"""Regression tests for scripts/findings-helper.sh read --severity filtering."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HELPER = ROOT / "scripts" / "findings-helper.sh"


def _seed_findings(tmp_path: Path) -> Path:
    findings = tmp_path / "peer-findings.jsonl"
    for sev, agent, cat, summary in (
        ("blocking", "fd-correctness", "api", "Blocking issue one"),
        ("notable", "fd-safety", "auth", "Notable issue two"),
    ):
        proc = subprocess.run(
            [str(HELPER), "write", str(findings), sev, agent, cat, summary, "src/a.py:10"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
    return findings


@pytest.mark.parametrize(
    ("extra_args", "expected_severities"),
    [
        ([], ["blocking", "notable"]),
        (["all"], ["blocking", "notable"]),
        (["blocking"], ["blocking"]),
        (["notable"], ["notable"]),
        (["--severity", "all"], ["blocking", "notable"]),
        (["--severity", "blocking"], ["blocking"]),
        (["--severity", "notable"], ["notable"]),
        (["--severity=all"], ["blocking", "notable"]),
        (["--severity=blocking"], ["blocking"]),
        (["--severity=notable"], ["notable"]),
    ],
)
def test_read_supports_positional_and_named_severity_filters(
    tmp_path: Path, extra_args: list[str], expected_severities: list[str]
):
    findings = _seed_findings(tmp_path)
    proc = subprocess.run(
        [str(HELPER), "read", str(findings), *extra_args],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == ""
    rows = json.loads(proc.stdout)
    assert [row["severity"] for row in rows] == expected_severities


@pytest.mark.parametrize(
    "bad_args",
    [
        ["--severity"],
        ["--severity="],
        ["--severity", "critical"],
        ["--severity=critical"],
        ["critical"],
        ["--unknown"],
        ["--severity", "blocking", "extra"],
        ["blocking", "extra"],
    ],
)
def test_read_fails_closed_on_invalid_severity_args(tmp_path: Path, bad_args: list[str]):
    findings = _seed_findings(tmp_path)
    proc = subprocess.run(
        [str(HELPER), "read", str(findings), *bad_args],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert proc.stderr.strip() != ""


@pytest.mark.parametrize(
    "missing_file_args",
    [
        [],
        [""],
        ["--severity", "blocking"],
        ["--severity=blocking"],
    ],
)
def test_read_rejects_omitted_or_empty_findings_file(missing_file_args: list[str]):
    # S3-3: omitting the file argument or passing "" must fail closed (exit 2), never return [].
    proc = subprocess.run(
        [str(HELPER), "read", *missing_file_args],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert proc.stderr.strip() != ""


def test_read_missing_file_validates_flags_before_returning_empty(tmp_path: Path):
    missing = tmp_path / "does-not-exist.jsonl"
    ok = subprocess.run(
        [str(HELPER), "read", str(missing), "--severity", "blocking"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok.returncode == 0
    assert json.loads(ok.stdout) == []

    bad = subprocess.run(
        [str(HELPER), "read", str(missing), "--severity", "bogus"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode == 2
    assert bad.stdout == ""


def test_read_missing_jq_fails_closed_with_exit_127(tmp_path: Path):
    # S3-1: missing or broken jq must exit 127, never silently return [] with exit 0.
    findings = _seed_findings(tmp_path)
    empty_bin = tmp_path / "no-jq-bin"
    empty_bin.mkdir()
    proc = subprocess.run(
        ["/usr/bin/env", f"PATH={empty_bin}", "/bin/bash", str(HELPER), "read", str(findings), "--severity", "blocking"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 127
    assert proc.stdout == ""
    assert "jq" in proc.stderr.lower()


def test_read_skips_malformed_non_object_and_bom_lines_with_warning(tmp_path: Path):
    # S3-1, S3-2, S3-4, N-9: malformed lines, scalar JSON lines, multi-value lines
    # (`42 {...}`), UTF-8 BOM on non-first lines, and unterminated final valid JSON line.
    findings = _seed_findings(tmp_path)
    with findings.open("ab") as fh:
        fh.write(b"{truncated-json\n")
        fh.write(b"42\n")
        fh.write(b'"scalar"\n')
        fh.write(b'42 {"severity":"blocking","agent":"fd-leak"}\n')
        fh.write(b'{"severity":"blocking"} {"severity":"notable"}\n')
        fh.write(
            b'\xef\xbb\xbf{"severity":"blocking","agent":"fd-bom","category":"bom","summary":"BOM line","file_refs":[],"timestamp":"2026-12-18T00:00:00Z"}\n'
        )
        # Unterminated final valid blocking record (no trailing newline)
        fh.write(
            b'{"severity":"blocking","agent":"fd-tail","category":"tail","summary":"Unterminated tail","file_refs":[],"timestamp":"2026-12-18T00:00:00Z"}'
        )

    proc = subprocess.run(
        [str(HELPER), "read", str(findings), "--severity", "blocking"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "skipped 5 invalid JSONL line(s)" in proc.stderr
    rows = json.loads(proc.stdout)
    assert [row["agent"] for row in rows] == ["fd-correctness", "fd-bom", "fd-tail"]

    # N-9: read ... all must NEVER leak scalar 42 from multi-value lines
    proc_all = subprocess.run(
        [str(HELPER), "read", str(findings), "all"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_all.returncode == 0, proc_all.stderr
    assert "skipped 5 invalid JSONL line(s)" in proc_all.stderr
    all_rows = json.loads(proc_all.stdout)
    assert all(isinstance(row, dict) for row in all_rows)
    assert [row["agent"] for row in all_rows] == [
        "fd-correctness",
        "fd-safety",
        "fd-bom",
        "fd-tail",
    ]


def test_write_branch_preserves_melange_redaction_and_flock_guard():
    # S3-5: guard against accidental removal of the write-path melange redaction chokepoint.
    src = HELPER.read_text(encoding="utf-8")
    assert "hooks/redact-melange-write.py\" --filter" in src
    assert "flock -x 203" in src
    assert os.access(HELPER, os.X_OK)
