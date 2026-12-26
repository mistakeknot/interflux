"""Tests for mk-f313.4: lazy-loaded roster and hook fast paths."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
HOOKS_DIR = ROOT / "hooks"
REFS_DIR = ROOT / "skills" / "flux-engine" / "references"


def _load_roster_loader():
    spec = importlib.util.spec_from_file_location("roster_loader", SCRIPTS_DIR / "roster-loader.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _pyyaml_awareness_reference(yaml_text: str) -> str:
    """Reference PyYAML implementation matching hooks/session-start.sh contract."""
    try:
        d = yaml.safe_load(yaml_text)
        if not isinstance(d, dict):
            return ""
        models = d.get("models")
        if not isinstance(models, dict):
            return ""
        msgs: list[str] = []
        requalify = [
            str(k) for k, v in models.items() if isinstance(v, dict) and v.get("requalification_needed")
        ]
        if requalify:
            msgs.append(f"[fluxbench] {len(requalify)} model(s) need requalification: {', '.join(requalify[:3])}")
        candidates = [
            str(k)
            for k, v in models.items()
            if isinstance(v, dict) and v.get("status") == "candidate" and not v.get("fluxbench")
        ]
        if candidates:
            suffix = f" (+{len(candidates) - 3} more)" if len(candidates) > 3 else ""
            msgs.append(f"[fluxbench] {len(candidates)} unqualified candidate(s): {', '.join(candidates[:3])}{suffix}")
        return "\n".join(msgs)
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# Lazy-loaded agent roster (IF-6 + IF-8)
# ---------------------------------------------------------------------------


def test_roster_slices_stay_in_sync_with_agent_frontmatter() -> None:
    rl = _load_roster_loader()
    errors = rl.verify_roster_sync()
    assert errors == [], f"Roster slices out of sync: {errors}"

    proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "roster-loader.py"), "--verify-sync"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_verify_roster_sync_detects_deleted_agent_swapped_risks_and_empty_cross_ai(tmp_path: Path) -> None:
    """IF-6: verify_roster_sync enforces 1:1 row equality, per-agent Risk Addressed, and cross-AI content."""
    rl = _load_roster_loader()

    def make_copy(name: str) -> tuple[Path, Path]:
        base = tmp_path / name
        agents = base / "agents"
        refs = base / "refs"
        shutil.copytree(ROOT / "agents", agents)
        shutil.copytree(REFS_DIR, refs)
        return agents, refs

    # 1. Deleting agents/review/fd-safety.md leaves a stale row in agent-roster.md -> MUST FAIL.
    a1, r1 = make_copy("deleted-agent")
    (a1 / "review" / "fd-safety.md").unlink()
    errs_del = rl.verify_roster_sync(agents_dir=a1, refs_dir=r1)
    assert any("fd-safety" in e and "stale/extra" in e for e in errs_del), errs_del

    # 2. Adding a new agent .md on disk absent from roster -> MUST FAIL.
    a2, r2 = make_copy("extra-agent")
    (a2 / "review" / "fd-extra.md").write_text(
        "---\nname: fd-extra\nrisk_addressed: Phantom risk — detail\n---\nbody\n"
    )
    errs_add = rl.verify_roster_sync(agents_dir=a2, refs_dir=r2)
    assert any("fd-extra" in e and "missing" in e for e in errs_add), errs_add

    # 3. Swapping Risk Addressed between fd-architecture and fd-safety -> MUST FAIL for both!
    a3, r3 = make_copy("swapped-risks")
    roster_file = r3 / "agent-roster.md"
    txt = roster_file.read_text()
    txt = txt.replace("Structural decay", "__SWAP_SENTINEL__")
    txt = txt.replace("Security and deployment harm", "Structural decay")
    txt = txt.replace("__SWAP_SENTINEL__", "Security and deployment harm")
    roster_file.write_text(txt)
    errs_swap = rl.verify_roster_sync(agents_dir=a3, refs_dir=r3)
    assert any("fd-architecture" in e and "Risk Addressed" in e for e in errs_swap), errs_swap
    assert any("fd-safety" in e and "Risk Addressed" in e for e in errs_swap), errs_swap

    # 4. Empty roster-cross-ai.md or stripped Oracle invocation -> MUST FAIL.
    a4, r4 = make_copy("empty-cross-ai")
    (r4 / "roster-cross-ai.md").write_text("")
    errs_empty = rl.verify_roster_sync(agents_dir=a4, refs_dir=r4)
    assert any("roster-cross-ai.md" in e and "empty" in e for e in errs_empty), errs_empty

    (r4 / "roster-cross-ai.md").write_text("# Cross-AI\nNo invocation instructions.\n")
    errs_missing_oracle = rl.verify_roster_sync(agents_dir=a4, refs_dir=r4)
    assert any("oracle-council" in e for e in errs_missing_oracle), errs_missing_oracle
    assert any("oracle --wait" in e for e in errs_missing_oracle), errs_missing_oracle


def test_roster_loader_cli_supports_documented_list_invocations() -> None:
    """IF-8: every documented --list --category invocation exits 0 with accurate counts."""
    expected_counts = {
        "technical": 7,
        "cognitive": 5,
        "research": 5,
        "all": 17,
    }
    for cat, expected in expected_counts.items():
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "roster-loader.py"), "--list", "--category", cat],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"--list --category {cat} failed: {proc.stderr}"
        payload = json.loads(proc.stdout)
        assert payload["count"] == expected


def test_lazy_roster_code_review_loads_only_technical_frontmatter_headers() -> None:
    rl = _load_roster_loader()
    cats = rl.categories_for_invocation("review", "code")
    assert cats == ("technical",)

    entries, bytes_read = rl.load_roster_entries(cats)
    names = {e["name"] for e in entries}
    assert len(entries) == 7
    assert "fd-architecture" in names
    assert "fd-safety" in names
    assert "fd-systems" not in names
    assert "repo-research-analyst" not in names
    full_review_bytes = sum(p.stat().st_size for p in (ROOT / "agents" / "review").glob("*.md"))
    assert bytes_read < full_review_bytes * 0.15, (
        f"Expected header-only lazy read (<15% of {full_review_bytes}B), read {bytes_read}B"
    )
    for e in entries:
        assert e["risk_short"] and e["risk_short"] != "—"
        assert e["subagent_type"] == f"pollard:{e['name']}"


def test_lazy_roster_document_and_research_modes_are_scoped() -> None:
    rl = _load_roster_loader()

    doc_cats = rl.categories_for_invocation("review", "document")
    assert doc_cats == ("technical", "cognitive")
    doc_entries, _ = rl.load_roster_entries(doc_cats)
    assert len(doc_entries) == 12
    assert {e["category"] for e in doc_entries} == {"technical", "cognitive"}

    res_cats = rl.categories_for_invocation("research", "research")
    assert res_cats == ("research",)
    res_entries, _ = rl.load_roster_entries(res_cats)
    assert len(res_entries) == 5
    assert all(e["subagent_type"] == f"pollard:{e['name']}" for e in res_entries)


def test_lazy_single_agent_lookup_on_demand() -> None:
    rl = _load_roster_loader()
    header_only = rl.load_single_agent("fd-safety", frontmatter_only=True)
    assert header_only["subagent_type"] == "pollard:fd-safety"
    assert header_only["risk_short"] == "Security and deployment harm"
    assert "content" not in header_only
    assert header_only["bytes_read"] < 800

    full = rl.load_single_agent("fd-safety", frontmatter_only=False)
    assert "content" in full
    assert full["bytes_read"] > header_only["bytes_read"] * 5

    with pytest.raises(ValueError):
        rl.load_single_agent("../etc/passwd")
    with pytest.raises(FileNotFoundError):
        rl.load_single_agent("fd-does-not-exist")


def test_roster_reference_and_compact_skill_stay_lean() -> None:
    roster_bytes = (REFS_DIR / "agent-roster.md").stat().st_size
    assert roster_bytes < 3000, f"agent-roster.md should stay lean (<3KB), got {roster_bytes}B"
    for slice_name in ("roster-cognitive.md", "roster-research.md", "roster-cross-ai.md"):
        assert (REFS_DIR / slice_name).is_file(), f"missing lazy slice {slice_name}"

    compact = (ROOT / "skills" / "flux-engine" / "SKILL-compact.md").read_text()
    assert "Agent Roster (Lazy-Loaded On Demand)" in compact
    assert "oracle --wait --timeout 1800" not in compact


# ---------------------------------------------------------------------------
# Optimized hooks: PyYAML parity + fast-path proof + \uXXXX escape safety (IF-4, IF-5)
# ---------------------------------------------------------------------------


def test_session_start_hook_matches_python_yaml_awareness_parity_and_fast_path(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / ".config" / "interflux").mkdir(parents=True)
    (home / ".config" / "interflux" / ".initialized").touch()

    # Stub python3 in PATH to prove clean real model-registry.yaml takes pure-awk fast path (0 python3 calls).
    stub_bin = tmp_path / "stub_bin"
    stub_bin.mkdir()
    py_marker = tmp_path / "python3-invoked"
    py_stub = stub_bin / "python3"
    py_stub.write_text(f"#!/usr/bin/env bash\necho invoked >> {py_marker}\nexit 99\n")
    py_stub.chmod(0o755)

    reg_path = ROOT / "config" / "flux-drive" / "model-registry.yaml"
    expected_real = _pyyaml_awareness_reference(reg_path.read_text())
    env = os.environ.copy()
    env["HOME"] = str(home)
    env["PATH"] = f"{stub_bin}:{env['PATH']}"
    env["CLAUDE_PLUGIN_ROOT"] = str(ROOT)
    env["INTERMOD_LIB"] = str(home / "nonexistent-interbase.sh")

    proc = subprocess.run(
        ["bash", str(HOOKS_DIR / "session-start.sh")],
        input='{"session_id":"parity-1"}',
        text=True,
        capture_output=True,
        env=env,
        check=True,
    )
    assert proc.stdout == ""
    assert not py_marker.exists(), "Clean model-registry.yaml must stay on pure-awk fast path without spawning python3"
    log_text = (home / ".interflux" / "fluxbench-awareness.log").read_text().strip()
    hook_msg = log_text.split("] ", 1)[1]
    assert hook_msg == expected_real

    # Synthetic registry with requalification_needed + qualified fluxbench dict + budget signal
    synth_reg = tmp_path / "synth-registry.yaml"
    synth_reg.write_text(
        "models:\n"
        "  alpha-model:\n"
        "    status: qualified\n"
        "    requalification_needed: true\n"
        "    fluxbench:\n"
        "      format_compliance: 0.95\n"
        "  beta-model:\n"
        "    status: candidate\n"
        "    fluxbench:\n"
        "      format_compliance: 0.90\n"
        "  gamma-model:\n"
        "    status: candidate\n"
        "    fluxbench: null\n"
    )
    interband = tmp_path / "interband"
    (interband / "interstat" / "budget").mkdir(parents=True)
    (interband / "interstat" / "budget" / "sess-9.json").write_text(
        json.dumps({"payload": {"pct_consumed": 40}})
    )
    env_file = tmp_path / "claude.env"
    env_file.touch()

    home2 = tmp_path / "home2"
    (home2 / ".config" / "interflux").mkdir(parents=True)
    (home2 / ".config" / "interflux" / ".initialized").touch()
    env2 = os.environ.copy()
    env2.update(
        {
            "HOME": str(home2),
            "CLAUDE_PLUGIN_ROOT": str(ROOT),
            "INTERMOD_LIB": str(home2 / "nonexistent"),
            "MODEL_REGISTRY": str(synth_reg),
            "INTERBAND_ROOT": str(interband),
            "CLAUDE_ENV_FILE": str(env_file),
            "INTERSTAT_TOKEN_BUDGET": "100000",
        }
    )
    env2.pop("FLUX_BUDGET_REMAINING", None)

    subprocess.run(
        ["bash", str(HOOKS_DIR / "session-start.sh")],
        input='{"session_id":"sess-9"}',
        text=True,
        capture_output=True,
        env=env2,
        check=True,
    )
    log2 = (home2 / ".interflux" / "fluxbench-awareness.log").read_text()
    assert "[fluxbench] 1 model(s) need requalification: alpha-model" in log2
    assert "[fluxbench] 1 unqualified candidate(s): gamma-model" in log2
    assert "beta-model" not in log2
    assert "export FLUX_BUDGET_REMAINING=60000" in env_file.read_text()


@pytest.mark.parametrize(
    ("case_name", "yaml_content"),
    [
        (
            "quoted-hash",
            'models:\n  "m#1":\n    status: "candidate" # inline comment\n    requalification_needed: "no#comment"\n    fluxbench: null\n',
        ),
        (
            "quoted-colon",
            'models:\n  "org:model":\n    status: candidate\n    fluxbench: null\n',
        ),
        (
            "flow-style",
            "models:\n  flow-m: { status: candidate, fluxbench: null }\n  flow-ok: { status: candidate, fluxbench: { a: 1 } }\n",
        ),
        (
            "yaml-bool-scalars",
            "models:\n  m-off:\n    status: qualified\n    requalification_needed: off\n  m-no:\n    status: qualified\n    requalification_needed: no\n  m-yes:\n    status: qualified\n    requalification_needed: yes\n  m-on:\n    status: qualified\n    requalification_needed: on\n",
        ),
        (
            "malformed-unbalanced-quotes-and-brackets",
            'models:\n  good-looking:\n    status: candidate\n    fluxbench: null\n  broken:\n    status: "unterminated\n    list: [1, 2\n',
        ),
        (
            "malformed-bad-indentation-after-scalar",
            "models:\n  good-looking:\n    status: candidate\n      unexpected_child: 1\n    fluxbench: null\n",
        ),
        (
            "if-r2-4-mixed-seq-then-map-same-block",
            "models:\n  good-a:\n    status: candidate\n    fluxbench: null\n    meta:\n      - item1\n      bad_key: 1\n",
        ),
        (
            "if-r2-4-mixed-map-then-seq-same-block",
            "models:\n  good-a:\n    status: candidate\n    fluxbench: null\n    meta:\n      k: v\n      - stray_item\n",
        ),
        (
            "if-r2-4-mixed-indent4-stray-seq",
            "models:\n  good-a:\n    status: candidate\n    fluxbench: null\n    - stray_seq\n",
        ),
        (
            "if-r2-4-nested-requalification-needed-mapping",
            "models:\n  nested-req:\n    status: qualified\n    requalification_needed:\n      reason: drift\n    fluxbench: null\n",
        ),
        (
            "if-r2-4-nested-requalification-needed-sequence",
            "models:\n  nested-req-seq:\n    status: qualified\n    requalification_needed:\n    - drift\n    fluxbench: null\n",
        ),
        (
            "if-r2-4-unquoted-bool-model-keys",
            "models:\n  yes:\n    status: candidate\n    fluxbench: null\n  no:\n    status: candidate\n    fluxbench: null\n  on:\n    status: qualified\n    requalification_needed: true\n  off:\n    status: qualified\n    requalification_needed: true\n  true:\n    status: candidate\n    fluxbench: null\n  false:\n    status: candidate\n    fluxbench: null\n  y:\n    status: candidate\n    fluxbench: null\n  N:\n    status: qualified\n    requalification_needed: true\n",
        ),
    ],
)
def test_session_start_adversarial_yaml_matches_pyyaml_byte_for_byte(
    tmp_path: Path, case_name: str, yaml_content: str
) -> None:
    """IF-4: complex/ambiguous/malformed YAML falls back to PyYAML with 100% byte-for-byte parity."""
    reg = tmp_path / f"{case_name}.yaml"
    reg.write_text(yaml_content)
    home = tmp_path / f"home-{case_name}"
    (home / ".config" / "interflux").mkdir(parents=True)
    (home / ".config" / "interflux" / ".initialized").touch()

    env = os.environ.copy()
    env.update(
        {
            "HOME": str(home),
            "CLAUDE_PLUGIN_ROOT": str(ROOT),
            "INTERMOD_LIB": str(home / "nonexistent"),
            "MODEL_REGISTRY": str(reg),
        }
    )

    proc = subprocess.run(
        ["bash", str(HOOKS_DIR / "session-start.sh")],
        input="{}",
        text=True,
        capture_output=True,
        env=env,
        check=True,
    )
    assert proc.stdout == ""
    log_path = home / ".interflux" / "fluxbench-awareness.log"
    actual = ""
    if log_path.exists():
        raw = log_path.read_text().strip()
        actual = raw.split("] ", 1)[1] if raw.startswith("[") and "] " in raw else raw

    expected = _pyyaml_awareness_reference(yaml_content)
    assert actual == expected, f"{case_name}: expected {expected!r}, got {actual!r}"


def test_session_start_and_write_capabilities_honor_json_unicode_escapes(tmp_path: Path) -> None:
    """IF-5: \\uXXXX JSON escapes bypass literal-substring fast paths and fall through to jq."""
    # 1. write-capabilities.sh with agent\u0043apabilities
    home = tmp_path / "home-caps"
    home.mkdir()
    fake_plugin = tmp_path / "plugin-esc"
    (fake_plugin / ".claude-plugin").mkdir(parents=True)
    (fake_plugin / ".claude-plugin" / "plugin.json").write_text(
        '{"agent\\u0043apabilities": {"./agents/review/fd-safety.md": ["read", "review"]}}'
    )
    env = os.environ.copy()
    env["HOME"] = str(home)
    env["CLAUDE_PLUGIN_ROOT"] = str(fake_plugin)
    subprocess.run(
        ["bash", str(HOOKS_DIR / "write-capabilities.sh")],
        input="{}",
        text=True,
        capture_output=True,
        env=env,
        check=True,
    )
    cap_file = home / ".config" / "clavain" / "capabilities-fd-safety.json"
    assert cap_file.is_file(), "agent\\u0043apabilities must bypass fast-path and extract capabilities"
    assert json.loads(cap_file.read_text()) == ["read", "review"]

    # 2. session-start.sh with session\u005fid
    home2 = tmp_path / "home-sess"
    (home2 / ".config" / "interflux").mkdir(parents=True)
    (home2 / ".config" / "interflux" / ".initialized").touch()
    interband = tmp_path / "interband"
    (interband / "interstat" / "budget").mkdir(parents=True)
    (interband / "interstat" / "budget" / "sess-u.json").write_text(
        json.dumps({"payload": {"pct_consumed": 25}})
    )
    env_file = tmp_path / "claude.env"
    env_file.touch()
    env2 = os.environ.copy()
    env2.update(
        {
            "HOME": str(home2),
            "CLAUDE_PLUGIN_ROOT": str(ROOT),
            "INTERMOD_LIB": str(home2 / "nonexistent"),
            "MODEL_REGISTRY": str(tmp_path / "no-registry.yaml"),
            "INTERBAND_ROOT": str(interband),
            "CLAUDE_ENV_FILE": str(env_file),
            "INTERSTAT_TOKEN_BUDGET": "100000",
        }
    )
    env2.pop("FLUX_BUDGET_REMAINING", None)
    subprocess.run(
        ["bash", str(HOOKS_DIR / "session-start.sh")],
        input='{"session\\u005fid":"sess-u"}',
        text=True,
        capture_output=True,
        env=env2,
        check=True,
    )
    assert "export FLUX_BUDGET_REMAINING=75000" in env_file.read_text()


def test_write_capabilities_hook_fast_path_and_extraction(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    env = os.environ.copy()
    env["HOME"] = str(home)
    env["CLAUDE_PLUGIN_ROOT"] = str(ROOT)

    # Current plugin.json has no agentCapabilities (only \u2014 in description) -> fast-path exit 0 without creating caps dir.
    subprocess.run(
        ["bash", str(HOOKS_DIR / "write-capabilities.sh")],
        input="{}",
        text=True,
        capture_output=True,
        env=env,
        check=True,
    )
    assert not (home / ".config" / "clavain").exists()

    # Synthetic plugin with agentCapabilities -> extracts per-agent files.
    fake_plugin = tmp_path / "plugin"
    (fake_plugin / ".claude-plugin").mkdir(parents=True)
    (fake_plugin / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"agentCapabilities": {"./agents/review/fd-safety.md": ["read", "review"]}})
    )
    env["CLAUDE_PLUGIN_ROOT"] = str(fake_plugin)
    subprocess.run(
        ["bash", str(HOOKS_DIR / "write-capabilities.sh")],
        input="{}",
        text=True,
        capture_output=True,
        env=env,
        check=True,
    )
    cap_file = home / ".config" / "clavain" / "capabilities-fd-safety.json"
    assert cap_file.is_file()
    assert json.loads(cap_file.read_text()) == ["read", "review"]


def test_redact_melange_wrapper_stays_intact_and_fail_closed(tmp_path: Path) -> None:
    wrapper = HOOKS_DIR / "redact-melange-write.sh"

    ok_proc = subprocess.run(
        ["/bin/bash", str(wrapper)],
        input=json.dumps({"tool_name": "Write", "tool_input": {"file_path": "/tmp/ordinary.py", "content": "x = 1"}}),
        text=True,
        capture_output=True,
        check=True,
    )
    assert ok_proc.stdout == ""

    fake_npm = "npm_" + "Z" * 36
    escaped_payload = (
        '{"tool_name":"Write","tool_input":'
        '{"file_path":"/tmp/docs/research/\\u0066lux-melange/run/finding.md",'
        f'"content":"{fake_npm}"'
        "}}"
    )
    esc_proc = subprocess.run(
        ["/bin/bash", str(wrapper)],
        input=escaped_payload,
        text=True,
        capture_output=True,
        check=True,
    )
    out = json.loads(esc_proc.stdout)
    assert out["hookSpecificOutput"]["updatedInput"]["content"] == "[REDACTED SECRET]"

    melange_cwd = tmp_path / "docs" / "research" / "flux-melange" / "run1"
    melange_cwd.mkdir(parents=True)
    cwd_proc = subprocess.run(
        ["/bin/bash", str(wrapper)],
        cwd=melange_cwd,
        input=json.dumps({"tool_name": "Bash", "tool_input": {"command": "echo secret > finding.md"}, "cwd": str(melange_cwd)}),
        text=True,
        capture_output=True,
        check=True,
    )
    assert json.loads(cwd_proc.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"

    bad_proc = subprocess.run(
        ["/bin/bash", str(wrapper)],
        input="not valid json",
        text=True,
        capture_output=True,
        check=True,
    )
    assert json.loads(bad_proc.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
