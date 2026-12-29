"""Regression guard verifying the flux-melange review-import feature is removed.

Also retains the public-hygiene and literal-secret checks for the staying
melange files that previously lived in test_melange_import_synthesis.py.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
HOOK = ROOT / "hooks" / "redact-melange-write.py"
ENGINE = ROOT / "skills" / "flux-melange-engine"
COMMAND = ROOT / "commands" / "flux-melange.md"

REMOVED_PATHS = (
    "scripts/import-melange-review.py",
    "scripts/scan-melange-import.py",
    "config/flux-melange/import-gitleaks.toml",
    "skills/flux-melange-engine/references/import-review.md",
    "tests/structural/test_melange_review_import.py",
    "tests/structural/test_melange_import_scan.py",
    "tests/structural/test_melange_import_synthesis.py",
    "tests/structural/_import_fixtures.py",
)

FORBIDDEN_MENTIONS = (
    "import-melange-review",
    "scan-melange-import",
    "import-review.md",
    "import-gitleaks.toml",
    "import_assimilation",
    "import_applicability",
    "import_scan",
    "import_completion",
    "fd-external-review",
    "allowed_import_command",
    "Step 2.5",
    "External review findings (unverified)",
    "MELANGE_IMPORT_PRIVATE_DENYLIST",
    "test_melange_import_synthesis",
    "test_melange_import_scan",
    "test_melange_review_import",
    "_import_fixtures",
    "melange-import-staging",
    "melange-import-v3",
    "receipt-headings-v2",
)


def _checked_files() -> list[Path]:
    # scripts/ci-checks.sh is intentionally excluded: it is registry-pinned to
    # the base recipe digest and its conditional `if [[ -f ... ]]` guard safely
    # skips deselection once test_melange_import_synthesis.py is absent.
    files = [
        COMMAND,
        ENGINE / "SKILL.md",
        HOOK,
        ROOT / "tests" / "structural" / "test_pre_commit_secret_scan.py",
    ]
    files.extend(sorted((ENGINE / "phases").glob("*.md")))
    files.extend(sorted((ENGINE / "references").glob("*.md")))
    return files


@pytest.mark.parametrize("relpath", REMOVED_PATHS)
def test_removed_import_files_do_not_exist(relpath: str):
    assert not (ROOT / relpath).exists(), f"removed import artifact still exists: {relpath}"


@pytest.mark.parametrize("path", _checked_files(), ids=lambda p: str(p.relative_to(ROOT)))
def test_no_import_feature_mentions_remain(path: Path):
    body = path.read_text(encoding="utf-8")
    found = [term for term in FORBIDDEN_MENTIONS if term in body]
    assert not found, f"{path.relative_to(ROOT)} still mentions removed import feature: {found}"


def test_command_retains_disabled_peer_mirror_notice():
    body = COMMAND.read_text(encoding="utf-8")
    assert "Peer mirrors" in body
    assert "temporarily disabled" in body
    assert "--peers=off" in body


def _bash_decision(command: str, *, env: dict[str, str] | None = None, cwd: str = "/tmp/proj") -> dict:
    proc = subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": command},
                "cwd": cwd,
            }
        ),
        text=True,
        capture_output=True,
        check=True,
        env=env,
    )
    return json.loads(proc.stdout) if proc.stdout.strip() else {}


@pytest.mark.parametrize(
    "command",
    [
        'python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/import-melange-review.py" '
        '--run-dir "/tmp/proj/docs/research/flux-melange/example-run" '
        '--receipt "/tmp/out/receipt.json" '
        '--report "/tmp/out/report.md" '
        f'--report-sha256 "{"a" * 64}"',
        'python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/import-melange-review.py" '
        "--run-dir /tmp/proj/docs/research/flux-melange/example-run "
        "--receipt /tmp/out/receipt.json "
        "--report /tmp/out/report.md "
        f'--report-sha256 {"a" * 64}',
        'python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/scan-melange-import.py" '
        '--run-dir "/tmp/proj/docs/research/flux-melange/example-run"',
        'python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/scan-melange-import.py" '
        "--run-dir /tmp/proj/docs/research/flux-melange/example-run",
    ],
)
@pytest.mark.parametrize("with_plugin_root", [False, True])
def test_hook_refuses_former_import_and_scan_commands(command: str, with_plugin_root: bool):
    env = {"PATH": "/usr/bin:/bin"}
    if with_plugin_root:
        env["CLAUDE_PLUGIN_ROOT"] = str(ROOT)
    result = _bash_decision(command, env=env)
    specific = result.get("hookSpecificOutput", {})
    assert specific.get("permissionDecision") == "deny", result
    assert command not in json.dumps(result)


# --- Public hygiene checks retained for staying melange files ----------------
# Patterns are assembled from fragments so this file does not match itself.
_HOSTS = "|".join(["zk" + "lw", "clavain" + r"\.local", "auta" + "rch", "getbb" + r"\.app"])
_BOARDS = "|".join(["SY" + "LV", "MS" + "Q", "IF" + "S", "AL" + "PH"])
HYGIENE_PATTERNS = {
    "home path": re.compile(r"/(?:ho" + "me|Us" + r"ers)/[A-Za-z0-9._-]+/"),
    "internal host": re.compile(rf"\b(?:{_HOSTS})\b", re.IGNORECASE),
    "ruling id": re.compile(r"\b[Qq][0-9]{3,5}\b"),
    "board key": re.compile(rf"\b(?:{_BOARDS})-[0-9]+\b"),
    "thread storage": re.compile("thread-" + "storage|" + r"\.bb-" + "machines|host-" + "data"),
    "email": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[a-z]{2,}"),
}

HYGIENE_FILES = (
    HOOK,
    ROOT / "tests" / "structural" / "test_melange_secret_redaction.py",
    Path(__file__).resolve(),
    COMMAND,
    ENGINE / "SKILL.md",
    ENGINE / "phases" / "assay.md",
    ENGINE / "phases" / "score.md",
    ENGINE / "phases" / "verify.md",
    ENGINE / "phases" / "synthesize.md",
    ENGINE / "references" / "ledger-schema.md",
    ENGINE / "references" / "heat-scoring.md",
    ENGINE / "references" / "fusion.md",
)


@pytest.mark.parametrize("label", sorted(HYGIENE_PATTERNS))
def test_public_melange_files_carry_no_internal_identifiers(label: str):
    pattern = HYGIENE_PATTERNS[label]
    offenders = []
    for path in HYGIENE_FILES:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if pattern.search(line):
                offenders.append(f"{path.relative_to(ROOT)}:{number}")
    assert not offenders, f"{label}: {offenders[:5]}"


def test_melange_files_carry_no_literal_synthetic_secrets():
    offenders = []
    patterns = [
        re.compile(r"AKIA[A-Z0-9]{16}"),
        re.compile(r"xox[abprs]-[A-Za-z0-9-]{10,}"),
        re.compile(r"sk_(?:live|test)_[A-Za-z0-9_-]{16,}"),
        re.compile(r"AIza[A-Za-z0-9_-]{35}"),
        re.compile(r"eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    ]
    # The baseline redaction test already carries a fake PEM header with no key
    # material; only that file is exempt, and only from the PEM pattern.
    pem_exempt = ROOT / "tests" / "structural" / "test_melange_secret_redaction.py"
    for path in HYGIENE_FILES:
        data = path.read_text(encoding="utf-8")
        for pattern in patterns:
            if path == pem_exempt and "PRIVATE KEY" in pattern.pattern:
                continue
            if pattern.search(data):
                offenders.append(f"{path.relative_to(ROOT)}: {pattern.pattern[:12]}")
    assert not offenders, offenders
