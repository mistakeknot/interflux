"""Structural, host-resolution, compatibility-shim, lazy-load, policy, and hygiene tests for Pollard Wave 3a modules."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
PLUGIN_JSON = ROOT / ".claude-plugin" / "plugin.json"
KIMI_JSON = ROOT / "kimi.plugin.json"
MODULES_JSON = ROOT / "config" / "pollard-modules.json"
CONTRACT_DOC = ROOT / "docs" / "spec" / "contracts" / "pollard-wave3a-modules.md"

EXPECTED_MODULE_IDS = ("intercraft", "intertrace", "intermonk", "interpeer")
EXPECTED_CORE_REVIEW_AGENTS = (
    "fd-architecture",
    "fd-correctness",
    "fd-decisions",
    "fd-game-design",
    "fd-people",
    "fd-perception",
    "fd-performance",
    "fd-quality",
    "fd-resilience",
    "fd-safety",
    "fd-systems",
    "fd-user-product",
)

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


def _parse_frontmatter(path: Path) -> tuple[dict | None, str]:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---"):
        return None, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return None, text
    return yaml.safe_load(parts[1]), parts[2]


def _load_modules() -> dict:
    assert MODULES_JSON.is_file(), f"missing {MODULES_JSON}"
    return json.loads(MODULES_JSON.read_text(encoding="utf-8"))


def _extract_intertrace_resolver_snippet() -> str:
    text = (ROOT / "skills" / "intertrace" / "GUIDE.md").read_text(encoding="utf-8")
    m = re.search(r"```bash\n(INTERTRACE_ROOT=\"\".*?)```", text, re.DOTALL)
    assert m, "INTERTRACE_ROOT resolver bash block not found in skills/intertrace/GUIDE.md"
    return m.group(1)


def _wave3a_files() -> list[Path]:
    files: list[Path] = [MODULES_JSON, CONTRACT_DOC]
    for rel_dir in (
        "skills/agent-native-architecture",
        "skills/intertrace",
        "skills/dialectic",
        "skills/interpeer-engine",
        "agents/modules",
        "lib",
    ):
        d = ROOT / rel_dir
        assert d.is_dir(), f"missing Wave 3a directory {rel_dir}"
        files.extend(sorted(p for p in d.rglob("*") if p.is_file()))
    for rel_file in (
        "commands/agent-native-audit.md",
        "commands/interpeer.md",
        "tests/test_intertrace_libs.bats",
    ):
        p = ROOT / rel_file
        assert p.is_file(), f"missing Wave 3a file {rel_file}"
        files.append(p)
    return sorted(set(files))


def _mk_tracer_libs(base: Path, libs: tuple[str, ...] = ("trace-events.sh", "trace-contracts.sh", "trace-companion.sh")) -> Path:
    ldir = base / "lib"
    ldir.mkdir(parents=True, exist_ok=True)
    for fname in libs:
        (ldir / fname).write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    return base


# ---------------------------------------------------------------------------
# Registry, manifests, real Claude Code name resolution & compatibility shims
# ---------------------------------------------------------------------------


def test_modules_registry_schema_and_four_zero_mcp_lazy_modules():
    data = _load_modules()
    assert data["schema_version"] == "pollard-modules/0.1"
    assert data["wave"] in ("wave-3a", "wave-3a+3b")
    assert data["host_plugin"] == "pollard"
    assert data["planned_cutover_plugin"] == "pollard"
    assert "mk-f313.18" in data["retirement_gate"]

    modules = data["modules"]
    wave3a_modules = [m for m in modules if m["id"] in EXPECTED_MODULE_IDS]
    assert tuple(m["id"] for m in wave3a_modules) == EXPECTED_MODULE_IDS

    seen_legacy: set[str] = set()
    seen_canonical: set[str] = set()
    for mod in modules:
        if mod["id"] in EXPECTED_MODULE_IDS:
            assert mod["mcp_servers"] == [], f"{mod['id']} must be zero-MCP"
        assert mod["eager_load"] is False, f"{mod['id']} must be lazy-loaded"
        assert mod["retirement_status"] == "active-compat-shim"
        assert re.fullmatch(r"[0-9a-f]{40}", mod["source_commit"]), (
            f"{mod['id']} source_commit must be a 40-char SHA"
        )
        for group, lkey, ckey in (
            ("skills", "legacy_invocation", "canonical_invocation"),
            ("commands", "legacy_invocation", "canonical_invocation"),
            ("agents", "legacy_subagent_type", "canonical_subagent_type"),
        ):
            for entry in mod[group]:
                legacy = entry[lkey]
                canonical = entry[ckey]
                assert legacy != canonical, f"circular shim alias: {legacy}"
                assert legacy not in seen_legacy, f"duplicate legacy alias: {legacy}"
                assert canonical not in seen_canonical, f"duplicate canonical target: {canonical}"
                seen_legacy.add(legacy)
                seen_canonical.add(canonical)


def test_host_name_resolution_contracts_for_skills_commands_and_agents():
    """Enforce real Claude Code host registration rules (P1-1, P1-2, P2-1):
    - Agents register as `<plugin>:<frontmatter name>` (never `<plugin>:<subdir>:<name>`).
    - Skills register by directory basename `<plugin>:<skill-dir>` and must match frontmatter `name`.
    - Skill directory basenames must never collide with command stems in plugin.json.
    """
    data = _load_modules()
    plugin = json.loads(PLUGIN_JSON.read_text(encoding="utf-8"))
    kimi = json.loads(KIMI_JSON.read_text(encoding="utf-8"))
    host = data["host_plugin"]
    planned = data["planned_cutover_plugin"]

    assert kimi["name"] == plugin["name"] == host == "pollard"
    assert kimi["version"] == plugin["version"]
    assert kimi["skills"] == "./skills/"
    assert kimi["commands"] == "./commands/"

    # Verify zero skill-directory vs command-stem collisions across the entire plugin.
    plugin_skill_dirs = {Path(p).name for p in plugin["skills"]}
    plugin_cmd_stems = {Path(p).stem for p in plugin["commands"]}
    collisions = plugin_skill_dirs & plugin_cmd_stems
    assert not collisions, f"skill directory names collide with command stems: {sorted(collisions)}"

    for mod in data["modules"]:
        legacy_plugin = mod["legacy_plugin"]

        for skill in mod["skills"]:
            sdir = ROOT / skill["path"]
            skill_md = sdir / "SKILL.md"
            assert skill_md.is_file(), f"missing {skill_md}"
            assert skill["path"] in plugin["skills"], (
                f"{skill['path']} missing from plugin.json skills"
            )
            fm, body = _parse_frontmatter(skill_md)
            assert isinstance(fm, dict)
            # Claude Code resolves skills by directory name; require exact match with frontmatter name.
            assert sdir.name == fm.get("name") == skill["name"], (
                f"skill dir {sdir.name!r}, frontmatter {fm.get('name')!r}, and registry {skill['name']!r} must match"
            )
            assert fm.get("description")
            assert len(body.strip()) > 50

            canon = skill["canonical_invocation"].lstrip("/")
            plan = skill["planned_pollard_invocation"].lstrip("/")
            assert canon == f"{host}:{sdir.name}", (
                f"canonical skill invocation {skill['canonical_invocation']!r} must resolve to {host}:{sdir.name}"
            )
            assert plan == f"{planned}:{sdir.name}", (
                f"planned skill invocation {skill['planned_pollard_invocation']!r} must resolve to {planned}:{sdir.name}"
            )
            assert sdir.name not in plugin_cmd_stems, (
                f"skill {sdir.name!r} collides with command /{sdir.name}"
            )
            if skill.get("guide_path"):
                assert (ROOT / skill["guide_path"]).is_file(), f"missing {skill['guide_path']}"
            if skill.get("canonical_skill_path"):
                assert (ROOT / skill["canonical_skill_path"]).is_file(), f"missing {skill['canonical_skill_path']}"
            if skill["compact_path"]:
                assert (ROOT / skill["compact_path"]).is_file()
            if skill["manifest_path"]:
                assert (ROOT / skill["manifest_path"]).is_file()

        for cmd in mod["commands"]:
            cmd_md = ROOT / cmd["path"]
            assert cmd_md.is_file(), f"missing {cmd_md}"
            assert cmd["path"] in plugin["commands"], (
                f"{cmd['path']} missing from plugin.json commands"
            )
            fm, body = _parse_frontmatter(cmd_md)
            assert isinstance(fm, dict) and cmd_md.stem == fm.get("name") == cmd["name"]
            assert fm.get("description")
            assert len(body.strip()) > 50
            assert cmd["canonical_invocation"] == f"/{host}:{cmd_md.stem}"
            assert cmd["planned_pollard_invocation"] == f"/{planned}:{cmd_md.stem}"
            assert cmd["legacy_invocation"] == f"/{legacy_plugin}:{cmd_md.stem}"

        for agent in mod["agents"]:
            agent_md = ROOT / agent["path"]
            assert agent_md.is_file(), f"missing {agent_md}"
            assert agent["path"] in plugin["agents"], (
                f"{agent['path']} missing from plugin.json agents"
            )
            fm, body = _parse_frontmatter(agent_md)
            assert isinstance(fm, dict) and fm.get("name") == agent["name"]
            if mod["id"] in EXPECTED_MODULE_IDS:
                assert fm.get("model") == "sonnet"
            else:
                assert fm.get("model") in ("haiku", "sonnet", "opus")
            assert len(body.strip()) > 50

            # Claude Code registers agents as <plugin>:<frontmatter name> (never <plugin>:<subdir>:<name>).
            assert agent["canonical_subagent_type"] == f"{host}:{fm['name']}", (
                f"invalid canonical_subagent_type {agent['canonical_subagent_type']!r}; expected {host}:{fm['name']!r}"
            )
            assert agent["planned_pollard_subagent_type"] == f"{planned}:{fm['name']}", (
                f"invalid planned_pollard_subagent_type {agent['planned_pollard_subagent_type']!r}"
            )
            assert agent["legacy_subagent_type"] == f"{legacy_plugin}:{fm['name']}", (
                f"invalid legacy_subagent_type {agent['legacy_subagent_type']!r}"
            )
            for key in ("legacy_subagent_type", "canonical_subagent_type", "planned_pollard_subagent_type"):
                assert agent[key].count(":") == 1, f"{key} must not include directory segment: {agent[key]!r}"

        for lib_rel in mod["libs"]:
            assert (ROOT / lib_rel).is_file(), f"missing {lib_rel}"


def test_every_skill_reference_link_resolves_on_disk():
    rx = re.compile(r"references/[A-Za-z0-9_./-]+\.md")
    for skill_dir_name in ("agent-native-architecture", "intertrace", "dialectic", "interpeer-engine"):
        sdir = ROOT / "skills" / skill_dir_name
        for fname in ("SKILL.md", "GUIDE.md", "SKILL-compact.md"):
            p = sdir / fname
            if not p.is_file():
                continue
            for ref in sorted(set(rx.findall(p.read_text(encoding="utf-8")))):
                assert (sdir / ref).is_file(), f"broken reference in {skill_dir_name}/{fname}: {ref}"


def test_dialectic_compact_manifest_and_upstream_attribution():
    ddir = ROOT / "skills" / "dialectic"
    manifest = json.loads((ddir / ".skill-compact-manifest.json").read_text(encoding="utf-8"))
    assert len(manifest) == 8
    for fname, expected in manifest.items():
        target = ddir / fname if fname in ("SKILL.md", "GUIDE.md") else ddir / "references" / fname
        assert target.is_file(), f"missing manifest target: {target}"
        actual = hashlib.sha256(target.read_bytes()).hexdigest()
        assert actual == expected, f"digest mismatch for {fname}: {actual} != {expected}"

    notice = ddir / "NOTICE.md"
    assert notice.is_file(), "skills/dialectic/NOTICE.md missing upstream attribution"
    ntext = notice.read_text(encoding="utf-8")
    assert "Kyle Mathews" in ntext
    assert "hegelian-dialectic-skill" in ntext
    assert "MIT License" in ntext


def test_agent_native_audit_command_uses_canonical_skill_with_legacy_shim():
    body = (ROOT / "commands" / "agent-native-audit.md").read_text(encoding="utf-8")
    assert "pollard:pollard-review" in body
    assert "skills/agent-native-architecture/GUIDE.md" in body
    assert "/pollard:agent-native-architecture" in body
    assert "/intercraft:agent-native-architecture" in body
    assert "Compatibility shim" in body


def test_interpeer_module_resolves_cleanly_and_preserves_dispatch_and_model_policy():
    assert not (ROOT / "skills" / "interpeer").exists(), (
        "skills/interpeer collides with commands/interpeer.md; must live at skills/interpeer-engine"
    )
    assert (ROOT / "skills" / "interpeer-engine" / "SKILL.md").is_file()
    assert (ROOT / "skills" / "interpeer-engine" / "GUIDE.md").is_file()

    cmd = (ROOT / "commands" / "interpeer.md").read_text(encoding="utf-8")
    assert "pollard:pollard-peer" in cmd
    assert "pollard:interpeer-engine" in cmd
    assert "/interpeer:interpeer" in cmd

    for rel in (
        "skills/interpeer-engine/GUIDE.md",
        "skills/interpeer-engine/SKILL-compact.md",
        "skills/pollard-peer/modes/peer.md",
    ):
        body = (ROOT / rel).read_text(encoding="utf-8")
        assert "scripts/dispatch.sh" in body
        assert "--role validation" in body
        assert "--producer-identity" in body
        assert "scripts/task-delivery.py" in body
        assert "--enrollment-id" in body
        assert not re.search(r"gpt-5\.2|ChatGPT\s+5\.2", body, re.IGNORECASE)
        for line in body.splitlines():
            if re.search(r"gpt-6\.2", line, re.IGNORECASE):
                assert re.search(r"never|forbid", line, re.IGNORECASE), (
                    f"{rel} mentions gpt-6.2 outside explicit prohibition: {line!r}"
                )

    skill_body = (ROOT / "skills/interpeer-engine/GUIDE.md").read_text(encoding="utf-8")
    assert "or vice versa" not in skill_body, "ambiguous API fallback 'or vice versa' must be removed"
    assert "explicitly authorized" in skill_body

    for rel in (
        "skills/interpeer-engine/references/oracle-reference.md",
        "skills/interpeer-engine/references/oracle-troubleshooting.md",
    ):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert not re.search(r"gpt-5\.2|ChatGPT\s+5\.2", text, re.IGNORECASE), (
            f"{rel} contains stale GPT-5.2 pin"
        )


def test_contract_and_repo_docs_match_wave3a_counts_and_host_names():
    contract = CONTRACT_DOC.read_text(encoding="utf-8")
    assert "pollard:modules:" not in contract
    assert "pollard:agent-native-reviewer" in contract
    assert "pollard:fd-integration" in contract
    assert "skills/interpeer-engine/" in contract

    for doc_name in ("README.md", "AGENTS.md", "CLAUDE.md"):
        doc = (ROOT / doc_name).read_text(encoding="utf-8")
        assert "26 " in doc and "12 " in doc and "18 " in doc, (
            f"{doc_name} should reflect 26 agents, 12 commands, and 18 skills"
        )


# ---------------------------------------------------------------------------
# Intertrace resolver & shell library behavioral checks (zero jq required)
# ---------------------------------------------------------------------------


def test_intertrace_resolver_all_edge_cases(tmp_path: Path):
    """Covers P2-1 + P3-1: plain CLAUDE_PLUGIN_ROOT substitution, spaces, partial dirs,
    pollard-before-intertrace precedence, release-over-dev sorting, symlinked cache base, and fallback.
    """
    snippet = _extract_intertrace_resolver_snippet()
    assert '"${CLAUDE_PLUGIN_ROOT}"' in snippet, "must use plain ${CLAUDE_PLUGIN_ROOT} for host substitution"
    assert "find -H" in snippet, "must use find -H so symlinked cache base dirs are traversed"

    def run_resolver(env: dict[str, str], custom_snippet: str = snippet) -> subprocess.CompletedProcess[str]:
        script = f"set -euo pipefail\n{custom_snippet}\nprintf '%s\\n' \"$INTERTRACE_ROOT\"\n"
        return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=15)

    base_env = {"PATH": os.environ["PATH"]}

    # 1. Plain ${CLAUDE_PLUGIN_ROOT} literal substitution (including spaces in path).
    spaced = _mk_tracer_libs(tmp_path / "plugin root with spaces")
    substituted = snippet.replace("${CLAUDE_PLUGIN_ROOT}", str(spaced))
    p1 = run_resolver({**base_env, "HOME": str(tmp_path / "empty-home")}, custom_snippet=substituted)
    assert p1.returncode == 0, p1.stderr
    assert p1.stdout.strip() == str(spaced)

    # 2. Partial directory (missing trace-companion.sh) MUST be skipped -> fails when no other dir exists.
    partial_mono = tmp_path / "partial-mono"
    _mk_tracer_libs(partial_mono / "interverse" / "interflux", ("trace-events.sh", "trace-contracts.sh"))
    p2 = run_resolver({**base_env, "HOME": str(tmp_path / "empty-home"), "MONOREPO_ROOT": str(partial_mono)})
    assert p2.returncode != 0
    assert "intertrace libraries not found" in p2.stderr

    # 3. Versioned pollard cache install beats BOTH direct legacy intertrace monorepo AND legacy cache.
    mono3 = tmp_path / "mono3"
    _mk_tracer_libs(mono3 / "interverse" / "intertrace")
    home3 = tmp_path / "home3"
    _mk_tracer_libs(home3 / ".claude/plugins/cache/interagency-marketplace/intertrace")
    _mk_tracer_libs(home3 / ".claude/plugins/cache/interagency-marketplace/pollard/0.3.10")
    p3 = run_resolver({**base_env, "HOME": str(home3), "MONOREPO_ROOT": str(mono3)})
    assert p3.returncode == 0, p3.stderr
    assert p3.stdout.strip() == str(home3 / ".claude/plugins/cache/interagency-marketplace/pollard/0.3.10")

    # 4. Release version 0.3.10 beats both 0.3.9 AND a 'dev' symlink in the same cache directory.
    home4 = tmp_path / "home4"
    cache4 = home4 / ".claude/plugins/cache/interagency-marketplace/pollard"
    _mk_tracer_libs(cache4 / "0.3.9")
    _mk_tracer_libs(cache4 / "0.3.10")
    dev_target = _mk_tracer_libs(tmp_path / "dev-checkout")
    (cache4 / "dev").symlink_to(dev_target)
    p4 = run_resolver({**base_env, "HOME": str(home4)})
    assert p4.returncode == 0, p4.stderr
    assert p4.stdout.strip() == str(cache4 / "0.3.10")

    # 5. Symlinked cache base directory IS traversed via find -H.
    home5 = tmp_path / "home5"
    real_cache5 = tmp_path / "real-cache-5"
    _mk_tracer_libs(real_cache5 / "0.3.4")
    mp5 = home5 / ".claude/plugins/cache/interagency-marketplace"
    mp5.mkdir(parents=True)
    (mp5 / "pollard").symlink_to(real_cache5)
    p5 = run_resolver({**base_env, "HOME": str(home5)})
    assert p5.returncode == 0, p5.stderr
    assert p5.stdout.strip() == str(mp5 / "pollard" / "0.3.4")

    # 6. Legacy intertrace fallback works when no pollard candidate exists.
    mono6 = tmp_path / "mono6"
    _mk_tracer_libs(mono6 / "interverse" / "intertrace")
    p6 = run_resolver({**base_env, "HOME": str(tmp_path / "empty-home"), "MONOREPO_ROOT": str(mono6)})
    assert p6.returncode == 0, p6.stderr
    assert p6.stdout.strip() == str(mono6 / "interverse" / "intertrace")


def test_intertrace_shell_libs_syntax_source_and_idempotency():
    expected = (
        ("trace-events.sh", "_trace_events_scan", "_LIB_TRACE_EVENTS_LOADED"),
        ("trace-contracts.sh", "_trace_contracts_scan", "_LIB_TRACE_CONTRACTS_LOADED"),
        ("trace-companion.sh", "_trace_companion_scan", "_LIB_TRACE_COMPANION_LOADED"),
    )
    for fname, fn_name, guard_var in expected:
        lib_path = ROOT / "lib" / fname
        syntax = subprocess.run(["bash", "-n", str(lib_path)], capture_output=True, text=True, timeout=15)
        assert syntax.returncode == 0, f"{fname} syntax error: {syntax.stderr}"

        check_cmd = (
            f'set -euo pipefail; '
            f'source "{lib_path}"; '
            f'source "{lib_path}"; '
            f'declare -F {fn_name} >/dev/null; '
            f'[[ "${{{guard_var}}}" == "1" ]]'
        )
        proc = subprocess.run(["bash", "-c", check_cmd], capture_output=True, text=True, timeout=15)
        assert proc.returncode == 0, f"{fname} source/idempotency check failed: {proc.stderr}"


# ---------------------------------------------------------------------------
# Lazy-loading isolation, frontmatter policy & public hygiene
# ---------------------------------------------------------------------------


def test_strict_lazy_loading_and_core_flux_drive_isolation():
    """Verify neither session-start nor flux-engine eagerly loads Wave 3a modules (P2-1)."""
    review_stems = tuple(sorted(p.stem for p in (ROOT / "agents" / "review").glob("*.md")))
    assert review_stems == EXPECTED_CORE_REVIEW_AGENTS, (
        f"agents/review/ must remain strictly the 12 core fd-* agents; got {review_stems}"
    )

    eager_forbidden_tokens = (
        "agent-native-architecture",
        "agent-native-audit",
        "agent-native-reviewer",
        "intertrace",
        "fd-integration",
        "dialectic",
        "interpeer-engine",
        "pollard:interpeer",
        "pollard-modules.json",
    )

    session_start = (ROOT / "hooks" / "session-start.sh").read_text(encoding="utf-8")
    for tok in (*eager_forbidden_tokens, "interpeer"):
        assert tok not in session_start, f"hooks/session-start.sh must not eagerly load {tok}"

    for rel in (
        "skills/flux-engine/SKILL.md",
        "skills/flux-engine/SKILL-compact.md",
        "skills/flux-engine/references/agent-roster.md",
    ):
        body = (ROOT / rel).read_text(encoding="utf-8")
        for tok in eager_forbidden_tokens:
            assert tok not in body, f"{rel} must not eagerly load Wave 3a module token {tok!r}"


def test_verify_frontmatter_strict_passes_with_folded_module_agents():
    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "verify_frontmatter.py"),
            "--strict",
            "--root",
            str(ROOT),
            "--agent-dir",
            "agents",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"verify_frontmatter.py failed:\n{proc.stdout}\n{proc.stderr}"
    lines = proc.stdout.splitlines()
    assert any(
        ln.startswith("AGREE\tagent-native-reviewer\treviewer\tsonnet\t")
        and ln.endswith("\tagents/modules/agent-native-reviewer.md")
        for ln in lines
    ), f"agent-native-reviewer not AGREE in output:\n{proc.stdout}"
    assert any(
        ln.startswith("AGREE\tfd-integration\treviewer\tsonnet\t")
        and ln.endswith("\tagents/modules/fd-integration.md")
        for ln in lines
    ), f"fd-integration not AGREE in output:\n{proc.stdout}"


@pytest.mark.parametrize("label", sorted(HYGIENE_PATTERNS))
def test_wave3a_public_files_have_no_private_identifiers_or_secrets(label: str):
    pattern = HYGIENE_PATTERNS[label]
    offenders: list[str] = []
    for path in _wave3a_files():
        for num, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if pattern.search(line):
                offenders.append(f"{path.relative_to(ROOT)}:{num}")
    assert not offenders, f"{label} matched in Wave 3a files: {offenders[:5]}"


def test_wave3a_files_have_clean_permissions_and_trailing_newlines():
    for path in _wave3a_files():
        mode = stat.S_IMODE(path.stat().st_mode)
        assert mode & stat.S_IROTH, f"{path.relative_to(ROOT)} must be world-readable (got {oct(mode)})"
        assert not (mode & stat.S_IXUSR), (
            f"{path.relative_to(ROOT)} should not have execute bit set (got {oct(mode)})"
        )
        raw = path.read_bytes()
        assert raw.endswith(b"\n"), f"{path.relative_to(ROOT)} missing trailing newline"
