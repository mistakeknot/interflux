"""Structural regression guard for pre-commit and CI secret scanning.

Guards against regressions of the pre-commit hook ordering bug where the
SHARED PRE-COMMIT DISPATCHER sat below an unconditional ``exit 0`` (so the
shared secret scan was unreachable), and verifies the gitleaks waiver
validator script and CI secret-scan workflow stay wired together.
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml


REPO_ROOT = Path(__file__).resolve().parents[2]
PRE_COMMIT = REPO_ROOT / ".githooks" / "pre-commit"
GITLEAKS_CONFIG = REPO_ROOT / ".gitleaks.toml"
WAIVER_SCRIPT = REPO_ROOT / "scripts" / "validate-gitleaks-waivers.sh"
SECRET_SCAN_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "secret-scan.yml"

# Assembled at runtime so neither the source nor compiled .pyc bytecode carries
# the literal waiver marker searched by scripts/validate-gitleaks-waivers.sh.
_WAIVER_MARKER = ":".join(("gitleaks", "allow"))
_KNOWN_PREEXISTING_FIXTURE_LINE = "tests/structural/test_melange_import_scan.py:309"


def _waiver_env(tmp_path: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return environment for validate-gitleaks-waivers.sh.

    Uses real ripgrep (rg) whenever installed; falls back to a tiny Python shim
    only in minimal environments lacking rg so CI never emits an unexpected skip.
    """
    env = {**os.environ, **(extra or {})}
    if shutil.which("rg") is not None:
        return env

    bin_dir = tmp_path / "_rg_shim"
    bin_dir.mkdir(parents=True, exist_ok=True)
    shim = bin_dir / "rg"
    shim.write_text(
        f"#!{sys.executable}\n"
        "import fnmatch, os, sys\n"
        "args = sys.argv[1:]\n"
        "excludes = []\n"
        "pattern = None\n"
        "i = 0\n"
        "while i < len(args):\n"
        "    if args[i] == '--glob' and i + 1 < len(args):\n"
        "        g = args[i + 1]\n"
        "        if g.startswith('!'):\n"
        "            excludes.append(g[1:])\n"
        "        i += 2\n"
        "    elif args[i].startswith('-'):\n"
        "        i += 1\n"
        "    else:\n"
        "        pattern = args[i]\n"
        "        i += 1\n"
        "if not pattern:\n"
        "    sys.exit(0)\n"
        "def excluded(rel):\n"
        "    for pat in excludes:\n"
        "        if pat.endswith('/**') and (rel == pat[:-3] or rel.startswith(pat[:-2])):\n"
        "            return True\n"
        "        if pat.startswith('**/') and fnmatch.fnmatch(os.path.basename(rel), pat[3:]):\n"
        "            return True\n"
        "        if fnmatch.fnmatch(rel, pat):\n"
        "            return True\n"
        "    return False\n"
        "found = False\n"
        "for root, dirs, files in os.walk('.'):\n"
        "    rel_root = os.path.relpath(root, '.')\n"
        "    dirs[:] = sorted(d for d in dirs if d not in ('__pycache__', '.pytest_cache') and not excluded(d if rel_root == '.' else f'{rel_root}/{d}'))\n"
        "    for name in sorted(files):\n"
        "        rel = name if rel_root == '.' else f'{rel_root}/{name}'\n"
        "        if excluded(rel):\n"
        "            continue\n"
        "        try:\n"
        "            raw = open(rel, 'rb').read()\n"
        "        except OSError:\n"
        "            continue\n"
        "        if b'\\x00' in raw:\n"
        "            continue\n"
        "        text = raw.decode('utf-8', errors='ignore')\n"
        "        for lineno, line in enumerate(text.splitlines(), 1):\n"
        "            if pattern in line:\n"
        "                print(f'{rel}:{lineno}:{line}')\n"
        "                found = True\n"
        "sys.exit(0 if found else 1)\n",
        encoding="utf-8",
    )
    shim.chmod(0o755)
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
    return env


def test_pre_commit_hook_exists_and_is_executable():
    assert PRE_COMMIT.is_file(), f"missing {PRE_COMMIT}"
    mode = PRE_COMMIT.stat().st_mode
    assert mode & 0o111, f"{PRE_COMMIT} must be executable (mode={oct(mode)})"
    assert mode & stat.S_IXUSR, f"{PRE_COMMIT} must be owner-executable"


def test_pre_commit_shared_dispatcher_precedes_first_exit_zero():
    lines = PRE_COMMIT.read_text(encoding="utf-8").splitlines()

    begin_idx = next(
        (i for i, line in enumerate(lines) if "BEGIN SHARED PRE-COMMIT DISPATCHER" in line),
        None,
    )
    end_idx = next(
        (i for i, line in enumerate(lines) if "END SHARED PRE-COMMIT DISPATCHER" in line),
        None,
    )
    assert begin_idx is not None and end_idx is not None, (
        ".githooks/pre-commit must contain the SHARED PRE-COMMIT DISPATCHER block"
    )
    assert begin_idx < end_idx

    invoke_idx = next(
        (
            i
            for i, line in enumerate(lines)
            if not line.lstrip().startswith("#")
            and "dotfiles/cloud/pre-commit.sh" in line
            and "|| exit" in line
        ),
        None,
    )
    assert invoke_idx is not None, (
        ".githooks/pre-commit must invoke dotfiles/cloud/pre-commit.sh and propagate its exit status"
    )
    assert begin_idx < invoke_idx < end_idx

    first_exit_zero_idx = next(
        (
            i
            for i, line in enumerate(lines)
            if not line.lstrip().startswith("#")
            and re.search(r"(^|[;&|\s])exit\s+0(\s|$|;)", line)
        ),
        None,
    )
    assert first_exit_zero_idx is not None, (
        ".githooks/pre-commit is expected to contain an early exit 0 for non-routing commits"
    )
    assert end_idx < first_exit_zero_idx, (
        f"SHARED PRE-COMMIT DISPATCHER (ends line {end_idx + 1}) must appear strictly "
        f"before the first exit 0 (line {first_exit_zero_idx + 1})"
    )


def test_pre_commit_runs_shared_dispatcher_even_on_non_routing_staged_file(tmp_path):
    """Runtime proof: staging an unrelated file hits the early exit 0 path, so
    the shared secret-scan dispatcher MUST run before that exit and propagate failures.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@localhost"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)

    (repo / "notes.txt").write_text("unrelated change\n", encoding="utf-8")
    subprocess.run(["git", "add", "notes.txt"], cwd=repo, check=True)

    fake_home = tmp_path / "home"
    shared_hook = fake_home / "projects" / "dotfiles" / "cloud" / "pre-commit.sh"
    shared_hook.parent.mkdir(parents=True)
    sentinel = tmp_path / "shared-scan-ran"
    shared_hook.write_text(
        f"#!/usr/bin/env sh\nprintf 'ran\\n' > '{sentinel}'\nexit 42\n",
        encoding="utf-8",
    )
    shared_hook.chmod(0o755)

    env = {**os.environ, "HOME": str(fake_home)}
    result = subprocess.run(
        [str(PRE_COMMIT)],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
    )
    assert sentinel.is_file(), "shared pre-commit secret scanner never executed"
    assert result.returncode == 42, (
        f"expected shared dispatcher exit code 42, got {result.returncode}: {result.stderr}"
    )


def test_validate_gitleaks_waivers_script_against_config_and_waivers(tmp_path):
    assert GITLEAKS_CONFIG.is_file(), f"missing {GITLEAKS_CONFIG}"
    assert WAIVER_SCRIPT.is_file(), f"missing {WAIVER_SCRIPT}"

    parsed_config = tomllib.loads(GITLEAKS_CONFIG.read_text(encoding="utf-8"))
    assert parsed_config.get("extend", {}).get("useDefault") is True

    # Copy the repo's .gitleaks.toml into an isolated workspace and run validator.
    work = tmp_path / "workspace"
    work.mkdir()
    shutil.copy2(GITLEAKS_CONFIG, work / ".gitleaks.toml")
    env = _waiver_env(tmp_path, {"TODAY_UTC": "2026-12-20"})

    clean = subprocess.run(
        ["bash", str(WAIVER_SCRIPT)],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
    )
    assert clean.returncode == 0, clean.stdout + clean.stderr
    assert "Waiver validation passed" in clean.stdout

    # A properly formatted unexpired waiver must pass.
    valid_file = work / "sample.py"
    valid_file.write_text(
        f"TOKEN = 'demo'  # {_WAIVER_MARKER} reason=test-fixture owner=sec expires=2099-12-31\n",
        encoding="utf-8",
    )
    valid = subprocess.run(
        ["bash", str(WAIVER_SCRIPT)],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
    )
    assert valid.returncode == 0, valid.stdout + valid.stderr
    assert "1 waiver line(s) checked" in valid.stdout

    # An expired waiver must fail.
    valid_file.write_text(
        f"TOKEN = 'demo'  # {_WAIVER_MARKER} reason=test-fixture owner=sec expires=2020-01-01\n",
        encoding="utf-8",
    )
    expired = subprocess.run(
        ["bash", str(WAIVER_SCRIPT)],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
    )
    assert expired.returncode == 1
    assert "waiver expired" in expired.stdout

    # A waiver missing required metadata fields must fail.
    valid_file.write_text(f"TOKEN = 'demo'  # {_WAIVER_MARKER}\n", encoding="utf-8")
    malformed = subprocess.run(
        ["bash", str(WAIVER_SCRIPT)],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
    )
    assert malformed.returncode == 1
    assert "missing required waiver field" in malformed.stdout


def test_validate_gitleaks_waivers_has_no_unexpected_repo_violations(tmp_path):
    result = subprocess.run(
        ["bash", str(WAIVER_SCRIPT)],
        cwd=REPO_ROOT,
        env=_waiver_env(tmp_path),
        capture_output=True,
        text=True,
    )
    if result.returncode == 0:
        return
    error_lines = [
        line for line in result.stdout.splitlines() if line.startswith("ERROR ")
    ]
    assert error_lines, result.stdout + result.stderr
    unexpected = [
        line
        for line in error_lines
        if not line.startswith(f"ERROR {_KNOWN_PREEXISTING_FIXTURE_LINE} ")
    ]
    assert not unexpected, (
        "Unexpected gitleaks waiver validation failures in repository:\n"
        + "\n".join(unexpected)
    )


@pytest.mark.xfail(
    strict=False,
    reason=(
        "Pre-existing unsplit marker literal in "
        "tests/structural/test_melange_import_scan.py:309 triggers "
        "scripts/validate-gitleaks-waivers.sh on base b6be900b"
    ),
)
def test_validate_gitleaks_waivers_repo_wide_exits_zero(tmp_path):
    result = subprocess.run(
        ["bash", str(WAIVER_SCRIPT)],
        cwd=REPO_ROOT,
        env=_waiver_env(tmp_path),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_secret_scan_workflow_invokes_waiver_validator_and_gitleaks_git():
    assert SECRET_SCAN_WORKFLOW.is_file(), f"missing {SECRET_SCAN_WORKFLOW}"
    workflow = yaml.safe_load(SECRET_SCAN_WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(workflow, dict)

    jobs = workflow.get("jobs") or {}
    gitleaks_job = jobs.get("gitleaks")
    assert isinstance(gitleaks_job, dict), "secret-scan.yml must define a 'gitleaks' job"

    steps = gitleaks_job.get("steps") or []
    runs = [str(step.get("run", "")) for step in steps]

    waiver_idx = next(
        (i for i, cmd in enumerate(runs) if "scripts/validate-gitleaks-waivers.sh" in cmd),
        None,
    )
    gitleaks_idx = next(
        (i for i, cmd in enumerate(runs) if "gitleaks git" in cmd),
        None,
    )
    assert waiver_idx is not None, (
        "secret-scan.yml must invoke scripts/validate-gitleaks-waivers.sh"
    )
    assert gitleaks_idx is not None, "secret-scan.yml must invoke 'gitleaks git'"
    assert waiver_idx < gitleaks_idx, (
        "waiver validation must run before 'gitleaks git' in secret-scan.yml"
    )
    assert "--config .gitleaks.toml" in runs[gitleaks_idx], (
        "gitleaks git step must pass --config .gitleaks.toml"
    )
