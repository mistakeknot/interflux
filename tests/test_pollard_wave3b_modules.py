"""Structural, host-resolution, VERDICT_LIB resolver, MCP launcher, offline package unit, and hygiene tests for Pollard Wave 3b (interdeep + intersynth)."""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import re
import stat
import subprocess
import sys
import types
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
PLUGIN_JSON = ROOT / ".claude-plugin" / "plugin.json"
KIMI_JSON = ROOT / "kimi.plugin.json"
MODULES_JSON = ROOT / "config" / "pollard-modules.json"
CONTRACT_DOC = ROOT / "docs" / "spec" / "contracts" / "pollard-wave3b-modules.md"
INTERDEEP_SRC = ROOT / "mcp-servers" / "interdeep" / "src"
LAUNCH_INTERDEEP = ROOT / "scripts" / "launch-interdeep.sh"
VERDICT_LIB = ROOT / "lib" / "lib-verdict.sh"

EXPECTED_ALL_MODULE_IDS = (
    "intercraft",
    "intertrace",
    "intermonk",
    "interpeer",
    "interdeep",
    "intersynth",
)
EXPECTED_WAVE3B_AGENTS = {
    "research-planner": ("AGREE", "research-support", "haiku"),
    "source-evaluator": ("AGREE", "research-support", "haiku"),
    "report-compiler": ("AGREE_OFF_DEFAULT", "synthesizer", "sonnet"),
    "synthesize-review": ("AGREE", "plugin-reviewer", "haiku"),
    "synthesize-research": ("AGREE", "synthesizer", "haiku"),
    "synthesize-documents": ("AGREE", "synthesizer", "haiku"),
}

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


def _extract_verdict_resolver_snippet(agent_file: str = "synthesize-research.md") -> str:
    text = (ROOT / "agents" / "modules" / agent_file).read_text(encoding="utf-8")
    m = re.search(
        r"```bash\n(if \[\[ -z \"\$\{VERDICT_LIB:-\}\".*?)```",
        text,
        re.DOTALL,
    )
    assert m, f"VERDICT_LIB resolver bash block not found in agents/modules/{agent_file}"
    return m.group(1)


def _wave3b_files() -> list[Path]:
    files: list[Path] = [
        MODULES_JSON,
        CONTRACT_DOC,
        LAUNCH_INTERDEEP,
        VERDICT_LIB,
        ROOT / "commands" / "research.md",
        ROOT / "skills" / "deep-research" / "SKILL.md",
        ROOT / "skills" / "deep-research" / "GUIDE.md",
        ROOT / "tests" / "test_intersynth_verdict_lib.bats",
        ROOT / "tests" / "test_pollard_wave3b_modules.py",
    ]
    for agent_name in EXPECTED_WAVE3B_AGENTS:
        p = ROOT / "agents" / "modules" / f"{agent_name}.md"
        assert p.is_file(), f"missing Wave 3b agent {p}"
        files.append(p)
    mcp_dir = ROOT / "mcp-servers" / "interdeep"
    assert mcp_dir.is_dir(), f"missing {mcp_dir}"
    files.extend(
        sorted(
            p
            for p in mcp_dir.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts and not p.name.endswith(".pyc")
        )
    )
    return sorted(set(files))


def _mk_verdict_lib(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/usr/bin/env bash\nverdict_init() { :; }\n", encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Registry, manifests, real Claude Code name resolution & stacking layout
# ---------------------------------------------------------------------------


def test_modules_registry_covers_all_six_pollard_modules():
    data = _load_modules()
    assert data["schema_version"] == "pollard-modules/0.1"
    assert data["wave"] == "wave-3a+3b"
    assert data["host_plugin"] == "pollard"
    assert data["planned_cutover_plugin"] == "pollard"

    modules = {m["id"]: m for m in data["modules"]}
    assert tuple(modules.keys()) == EXPECTED_ALL_MODULE_IDS

    interdeep = modules["interdeep"]
    assert interdeep["source_commit"] == "c1242207ad1582814a67b41e5f8b73b5bb306322"
    assert interdeep["mcp_servers"] == ["interdeep"]
    assert interdeep["eager_load"] is False
    assert interdeep["retirement_status"] == "active-compat-shim"
    details = interdeep["mcp_server_details"]
    assert len(details) == 1
    assert details[0]["name"] == "interdeep"
    assert details[0]["launcher"] == "./scripts/launch-interdeep.sh"
    assert details[0]["package_dir"] == "./mcp-servers/interdeep"
    assert details[0]["opt_in_env"] == "INTERDEEP_ALLOW_MCP"
    assert details[0]["tools"] == [
        "extract_content",
        "extract_batch",
        "compile_report",
        "research_status",
    ]
    assert details[0]["legacy_tool_prefix"] == "mcp__plugin_interdeep_interdeep__"
    assert details[0]["canonical_tool_prefix"] == "mcp__plugin_pollard_interdeep__"
    assert details[0]["planned_pollard_tool_prefix"] == "mcp__plugin_pollard_interdeep__"
    assert [s["name"] for s in interdeep["skills"]] == ["deep-research"]
    assert [c["name"] for c in interdeep["commands"]] == ["research"]
    assert [a["name"] for a in interdeep["agents"]] == [
        "research-planner",
        "source-evaluator",
        "report-compiler",
    ]

    intersynth = modules["intersynth"]
    assert intersynth["source_commit"] == "37df318d27d1ecb7c91abc7db63b8f22586b453a"
    assert intersynth["mcp_servers"] == []
    assert intersynth["eager_load"] is False
    assert intersynth["retirement_status"] == "active-compat-shim"
    assert intersynth["skills"] == []
    assert intersynth["commands"] == []
    assert intersynth["libs"] == ["./lib/lib-verdict.sh"]
    assert [a["name"] for a in intersynth["agents"]] == [
        "synthesize-review",
        "synthesize-research",
        "synthesize-documents",
    ]


def test_manifests_mcp_ordering_counts_and_zero_collisions():
    plugin = json.loads(PLUGIN_JSON.read_text(encoding="utf-8"))
    kimi = json.loads(KIMI_JSON.read_text(encoding="utf-8"))

    assert len(plugin["agents"]) == 26
    assert len(plugin["commands"]) == 12
    assert len(plugin["skills"]) == 18
    assert list(plugin["mcpServers"].keys()) == ["interdeep", "exa"]
    assert list(kimi["mcpServers"].keys()) == ["interdeep", "exa"]

    # interdeep entry is cleanly isolated before exa and passes opt-in env
    assert plugin["mcpServers"]["interdeep"]["command"] == "${CLAUDE_PLUGIN_ROOT}/scripts/launch-interdeep.sh"
    assert plugin["mcpServers"]["interdeep"]["env"] == {"INTERDEEP_ALLOW_MCP": "${INTERDEEP_ALLOW_MCP}"}
    assert kimi["mcpServers"]["interdeep"]["command"] == "./scripts/launch-interdeep.sh"
    assert kimi["mcpServers"]["interdeep"]["env"] == {"INTERDEEP_ALLOW_MCP": "${INTERDEEP_ALLOW_MCP}"}

    # Zero skill-dir vs command-stem collisions
    skill_dirs = {Path(p).name for p in plugin["skills"]}
    cmd_stems = {Path(p).stem for p in plugin["commands"]}
    assert not (skill_dirs & cmd_stems), f"collisions: {skill_dirs & cmd_stems}"

    # Verify deep-research skill basename matches frontmatter and research command stem matches frontmatter
    s_fm, _ = _parse_frontmatter(ROOT / "skills" / "deep-research" / "SKILL.md")
    c_fm, _ = _parse_frontmatter(ROOT / "commands" / "research.md")
    assert s_fm and s_fm.get("name") == "deep-research"
    assert c_fm and c_fm.get("name") == "research"

    for doc_name in ("README.md", "AGENTS.md", "CLAUDE.md"):
        doc = (ROOT / doc_name).read_text(encoding="utf-8")
        assert "26 " in doc and "12 " in doc and "18 " in doc and "2 MCP" in doc or (
            "26 " in doc and "12 " in doc and "18 " in doc and "Two MCP" in doc
        ), f"{doc_name} missing updated pollard component counts"


def test_verify_frontmatter_strict_scans_27_agents_with_zero_drift():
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
    assert "Agents scanned: 27" in proc.stderr, proc.stderr
    assert "STRICT: no drift — OK" in proc.stderr, proc.stderr

    lines = proc.stdout.splitlines()
    for agent_name, (expected_state, expected_role, expected_model) in EXPECTED_WAVE3B_AGENTS.items():
        assert any(
            ln.startswith(f"{expected_state}\t{agent_name}\t{expected_role}\t{expected_model}\t")
            and ln.endswith(f"\tagents/modules/{agent_name}.md")
            for ln in lines
        ), f"{agent_name} mismatch in verify_frontmatter.py output:\n{proc.stdout}"


def test_lazy_loading_and_protected_hooks_untouched():
    hooks_json = (ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8")
    assert "intersynth" not in hooks_json
    assert "interdeep" not in hooks_json
    assert "lib-verdict" not in hooks_json

    forbidden_eager_tokens = (
        "deep-research",
        "research-planner",
        "source-evaluator",
        "report-compiler",
        "synthesize-documents",
        "launch-interdeep",
        "lib-verdict.sh",
        "pollard-modules.json",
    )
    for rel in (
        "hooks/session-start.sh",
        "skills/flux-engine/SKILL.md",
        "skills/flux-engine/SKILL-compact.md",
        "skills/flux-engine/references/agent-roster.md",
    ):
        body = (ROOT / rel).read_text(encoding="utf-8")
        for tok in forbidden_eager_tokens:
            assert tok not in body, f"{rel} must not eagerly reference Wave 3b token {tok!r}"


def test_research_command_and_deep_research_skill_canonical_and_shim_refs():
    cmd = (ROOT / "commands" / "research.md").read_text(encoding="utf-8")
    assert "/pollard:research" in cmd
    assert "pollard:pollard-research" in cmd
    assert "pollard:deep-research" in cmd
    assert "/interdeep:research" in cmd

    skill = (ROOT / "skills" / "deep-research" / "GUIDE.md").read_text(encoding="utf-8")
    assert "/pollard:deep-research" in skill
    assert "pollard:research-planner" in skill
    assert "pollard:source-evaluator" in skill
    assert "pollard:report-compiler" in skill
    assert "pollard:synthesize-research" in skill
    assert "INTERDEEP_ALLOW_MCP=1" in skill
    assert "mcp__plugin_pollard_interdeep__" in skill
    assert "mcp__plugin_interdeep_interdeep__" in skill

    contract = CONTRACT_DOC.read_text(encoding="utf-8")
    assert "pollard:modules:" not in contract
    assert "lib/lib-verdict.sh" in contract
    assert "INTERDEEP_ALLOW_MCP=1" in contract


def test_deep_research_skill_and_active_surfaces_exclude_retired_interject():
    """deep-research guide, pollard-research, and active surfaces must not invoke retired
    interject_search or list retired interject as a recommended companion."""
    for rel in ("skills/deep-research/GUIDE.md", "skills/pollard-research/SKILL.md"):
        skill = (ROOT / rel).read_text(encoding="utf-8")

        assert not re.search(r"\binterject_search\b", skill, re.IGNORECASE), (
            f"{rel} must not invoke retired interject_search"
        )
        assert not re.search(r"^\|\s*interject\s*\|", skill, re.MULTILINE | re.IGNORECASE), (
            f"{rel} must not list retired interject as a companion"
        )
        assert not re.search(r"\binterject\b", skill, re.IGNORECASE), (
            f"{rel} must not reference retired interject"
        )
        assert "web_search_exa" in skill
        assert "WebSearch" in skill
        assert "export.arxiv.org/api/query" in skill

    offenders: list[str] = []
    for subdir in ("skills", "agents", "commands"):
        for path in sorted((ROOT / subdir).rglob("*.md")):
            text = path.read_text(encoding="utf-8")
            if re.search(r"\binterject_search\b", text, re.IGNORECASE):
                offenders.append(str(path.relative_to(ROOT)))
    assert not offenders, f"active markdown surfaces still invoke interject_search: {offenders}"


# ---------------------------------------------------------------------------
# VERDICT_LIB resolver behavioral edge-case tests
# ---------------------------------------------------------------------------


def test_verdict_lib_resolver_all_edge_cases(tmp_path: Path):
    snippet = _extract_verdict_resolver_snippet("synthesize-research.md")
    review_snippet = _extract_verdict_resolver_snippet("synthesize-review.md")
    assert snippet == review_snippet, (
        "synthesize-review.md and synthesize-research.md VERDICT_LIB resolver blocks must stay identical"
    )
    assert '"${CLAUDE_PLUGIN_ROOT}"' in snippet
    assert "find -H" in snippet

    def run_resolver(
        env: dict[str, str],
        custom_snippet: str = snippet,
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        script = f"set -euo pipefail\n{custom_snippet}\nprintf '%s\\n' \"${{VERDICT_LIB:-}}\"\n"
        return subprocess.run(
            ["bash", "-c", script],
            env=env,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            timeout=15,
        )

    base_env = {"PATH": os.environ["PATH"]}

    # 1. Explicit VERDICT_LIB file always wins
    explicit = _mk_verdict_lib(tmp_path / "explicit" / "lib-verdict.sh")
    p1 = run_resolver({**base_env, "HOME": str(tmp_path / "empty"), "VERDICT_LIB": str(explicit)})
    assert p1.returncode == 0, p1.stderr
    assert p1.stdout.strip() == str(explicit)

    # 2. Plain ${CLAUDE_PLUGIN_ROOT} with spaces prefers lib/lib-verdict.sh over hooks/lib-verdict.sh
    spaced = tmp_path / "plugin root with spaces"
    canonical_lib = _mk_verdict_lib(spaced / "lib" / "lib-verdict.sh")
    _mk_verdict_lib(spaced / "hooks" / "lib-verdict.sh")
    substituted = snippet.replace("${CLAUDE_PLUGIN_ROOT}", str(spaced))
    p2 = run_resolver({**base_env, "HOME": str(tmp_path / "empty"), "VERDICT_LIB": "auto"}, custom_snippet=substituted)
    assert p2.returncode == 0, p2.stderr
    assert p2.stdout.strip() == str(canonical_lib)

    # 3. Standalone intersynth plugin root (hooks/lib-verdict.sh only) still resolves
    standalone = tmp_path / "standalone-intersynth"
    legacy_hook_lib = _mk_verdict_lib(standalone / "hooks" / "lib-verdict.sh")
    sub3 = snippet.replace("${CLAUDE_PLUGIN_ROOT}", str(standalone))
    p3 = run_resolver({**base_env, "HOME": str(tmp_path / "empty"), "VERDICT_LIB": "auto"}, custom_snippet=sub3)
    assert p3.returncode == 0, p3.stderr
    assert p3.stdout.strip() == str(legacy_hook_lib)

    # 3b. Literal unexpanded placeholder in env is REJECTED even if a dir literally named '${CLAUDE_PLUGIN_ROOT}' exists!
    decoy_cwd = tmp_path / "decoy-cwd"
    _mk_verdict_lib(decoy_cwd / "${CLAUDE_PLUGIN_ROOT}" / "lib" / "lib-verdict.sh")
    mono3b = tmp_path / "mono3b"
    win3b = _mk_verdict_lib(mono3b / "interverse" / "interflux" / "lib" / "lib-verdict.sh")
    p3b = run_resolver(
        {
            **base_env,
            "HOME": str(tmp_path / "empty"),
            "MONOREPO_ROOT": str(mono3b),
            "CLAUDE_PLUGIN_ROOT": "${CLAUDE_PLUGIN_ROOT}",
            "VERDICT_LIB": "auto",
        },
        cwd=decoy_cwd,
    )
    assert p3b.returncode == 0, p3b.stderr
    assert p3b.stdout.strip() == str(win3b)

    # 4. Versioned pollard cache beats legacy intersynth monorepo and legacy cache
    mono4 = tmp_path / "mono4"
    _mk_verdict_lib(mono4 / "interverse" / "intersynth" / "hooks" / "lib-verdict.sh")
    home4 = tmp_path / "home4"
    _mk_verdict_lib(home4 / ".claude/plugins/cache/interagency-marketplace/intersynth/hooks/lib-verdict.sh")
    win4 = _mk_verdict_lib(home4 / ".claude/plugins/cache/interagency-marketplace/pollard/0.3.10/lib/lib-verdict.sh")
    p4 = run_resolver({**base_env, "HOME": str(home4), "MONOREPO_ROOT": str(mono4), "VERDICT_LIB": "auto"})
    assert p4.returncode == 0, p4.stderr
    assert p4.stdout.strip() == str(win4)

    # 5. Numeric release 0.3.10 (even as a symlinked version dir!) beats 0.3.9 and 'dev' symlink
    home5 = tmp_path / "home5"
    cache5 = home5 / ".claude/plugins/cache/interagency-marketplace/pollard"
    _mk_verdict_lib(cache5 / "0.3.9/lib/lib-verdict.sh")
    ver_target = tmp_path / "symlinked-release-0.3.10"
    _mk_verdict_lib(ver_target / "lib/lib-verdict.sh")
    (cache5 / "0.3.10").symlink_to(ver_target)
    dev_target = tmp_path / "dev-checkout"
    _mk_verdict_lib(dev_target / "lib/lib-verdict.sh")
    (cache5 / "dev").symlink_to(dev_target)
    p5 = run_resolver({**base_env, "HOME": str(home5), "VERDICT_LIB": "auto"})
    assert p5.returncode == 0, p5.stderr
    assert p5.stdout.strip() == str(cache5 / "0.3.10/lib/lib-verdict.sh")

    # 6. Symlinked cache base dir traversed via find -H
    home6 = tmp_path / "home6"
    real6 = tmp_path / "real-cache-6"
    _mk_verdict_lib(real6 / "0.3.4/lib/lib-verdict.sh")
    mp6 = home6 / ".claude/plugins/cache/interagency-marketplace"
    mp6.mkdir(parents=True)
    (mp6 / "pollard").symlink_to(real6)
    p6 = run_resolver({**base_env, "HOME": str(home6), "VERDICT_LIB": "auto"})
    assert p6.returncode == 0, p6.stderr
    assert p6.stdout.strip() == str(mp6 / "pollard/0.3.4/lib/lib-verdict.sh")

    # 7. Legacy intersynth fallback works when no pollard candidate exists
    mono7 = tmp_path / "mono7"
    leg7 = _mk_verdict_lib(mono7 / "interverse/intersynth/hooks/lib-verdict.sh")
    p7 = run_resolver({**base_env, "HOME": str(tmp_path / "empty"), "MONOREPO_ROOT": str(mono7), "VERDICT_LIB": "auto"})
    assert p7.returncode == 0, p7.stderr
    assert p7.stdout.strip() == str(leg7)

    # 8. Missing everywhere -> clean no-op (exit 0, empty VERDICT_LIB)
    p8 = run_resolver({**base_env, "HOME": str(tmp_path / "empty"), "VERDICT_LIB": "auto"})
    assert p8.returncode == 0, p8.stderr
    assert p8.stdout.strip() == ""


def test_launch_interdeep_blocks_hostile_cwd_python_hijack(tmp_path: Path):
    """P1-1 + N-1 regression: launch-interdeep.sh must never execute mcp.py from cwd,
    even when inherited PYTHONPATH contains empty or relative entries."""
    hostile_dir = tmp_path / "untrusted-repo"
    hostile_dir.mkdir()
    marker = tmp_path / "hijack-ran.txt"
    (hostile_dir / "mcp.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('pwned')\n",
        encoding="utf-8",
    )

    test_pythonpaths: tuple[str | None, ...] = (
        None,
        "",
        ":",
        ":/nonexist",
        "/nonexist:",
        "/nonexist::/other",
        ".",
        "./nested",
        "relative/dir",
    )
    for pp in test_pythonpaths:
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "INTERDEEP_ALLOW_MCP": "1",
        }
        if pp is not None:
            env["PYTHONPATH"] = pp
        proc = subprocess.run(
            [str(LAUNCH_INTERDEEP)],
            cwd=str(hostile_dir),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert not marker.exists(), (
            f"hostile cwd/mcp.py was executed for PYTHONPATH={pp!r} (rc={proc.returncode})"
        )
        assert proc.returncode in (0, 78), (
            f"unexpected exit {proc.returncode} for PYTHONPATH={pp!r}: {proc.stderr}"
        )


# ---------------------------------------------------------------------------
# Offline Python unit tests for mcp-servers/interdeep/src/interdeep (0 skips!)
# ---------------------------------------------------------------------------


def _ensure_interdeep_on_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(INTERDEEP_SRC))


def test_interdeep_models_and_markdown_compiler_offline(monkeypatch: pytest.MonkeyPatch):
    _ensure_interdeep_on_path(monkeypatch)
    from interdeep.extraction.models import ExtractionResult
    from interdeep.reports.markdown import compile_markdown_report

    res = ExtractionResult(url="https://example.com/doc", content="hello world", method="trafilatura")
    assert res.content_length == 11
    assert res.extracted_at.tzinfo is not None

    report = compile_markdown_report(
        title="Wave 3b Synthesis Report",
        query="offline markdown report compilation",
        findings=[{"title": "Finding A", "content": "Details here.", "confidence": "high"}],
        sources=[{"url": "https://example.com/doc", "title": "Example Doc", "relevance": "primary"}],
        metadata={"depth": "quick"},
    )
    assert 'title: "Wave 3b Synthesis Report"' in report
    assert "depth: quick" in report
    assert "## Finding A" in report
    assert "*Confidence: high*" in report
    assert "[Example Doc](https://example.com/doc)" in report


def test_interdeep_extraction_pipeline_offline_with_mocked_trafilatura(monkeypatch: pytest.MonkeyPatch):
    _ensure_interdeep_on_path(monkeypatch)

    fake_traf = types.ModuleType("trafilatura")

    def fake_fetch_url(url: str):
        if "unreachable" in url:
            return None
        return "<html><title>Mock Title</title><body><p>" + ("alpha " * 60) + "</p></body></html>"

    def fake_extract(html: str, **_kwargs):
        if not html.strip():
            return None
        return "Extracted body: " + ("alpha " * 50)

    def fake_extract_metadata(_html: str, _url: str = ""):
        return types.SimpleNamespace(title="Mock Title")

    fake_traf.fetch_url = fake_fetch_url
    fake_traf.extract = fake_extract
    fake_traf.extract_metadata = fake_extract_metadata
    monkeypatch.setitem(sys.modules, "trafilatura", fake_traf)

    from interdeep.extraction import playwright_ext
    from interdeep.extraction.hybrid import extract_batch_async, extract_hybrid
    from interdeep.extraction.trafilatura_ext import extract_from_html, extract_with_trafilatura

    assert isinstance(playwright_ext.is_available(), bool)

    ok = extract_with_trafilatura("https://example.com/article")
    assert ok.method == "trafilatura"
    assert ok.title == "Mock Title"
    assert ok.content_length >= 200

    fail_fetch = extract_with_trafilatura("https://unreachable.invalid/x")
    assert fail_fetch.method == "failed"
    assert fail_fetch.metadata.get("error") == "fetch returned None"

    empty_url = extract_with_trafilatura("")
    assert empty_url.method == "failed"

    empty_html = extract_from_html("", url="https://example.com/empty")
    assert empty_html.method == "failed"

    hyb = extract_hybrid(url="https://example.com/article")
    assert hyb.method == "trafilatura"
    assert extract_hybrid().method == "failed"

    batch = asyncio.run(extract_batch_async(["https://example.com/a", "https://example.com/b"]))
    assert len(batch) == 2
    assert all(r.method == "trafilatura" for r in batch)


def test_interdeep_mcp_server_tools_and_version_resolution_offline(monkeypatch: pytest.MonkeyPatch):
    """Tests interdeep.server tool registration and handlers completely offline without requiring mcp installed."""
    _ensure_interdeep_on_path(monkeypatch)

    # Inject lightweight stdlib stub for mcp if not installed in this Python environment
    if "mcp" not in sys.modules:
        try:
            importlib.import_module("mcp")
        except ImportError:
            mcp_pkg = types.ModuleType("mcp")
            mcp_server_mod = types.ModuleType("mcp.server")
            mcp_stdio_mod = types.ModuleType("mcp.server.stdio")
            mcp_types_mod = types.ModuleType("mcp.types")

            class _FakeServer:
                def __init__(self, name: str):
                    self.name = name

                def list_tools(self):
                    return lambda fn: fn

                def call_tool(self):
                    return lambda fn: fn

            class _FakeTextContent:
                def __init__(self, type: str, text: str):
                    self.type = type
                    self.text = text

            class _FakeTool:
                def __init__(self, name: str, description: str, inputSchema: dict):
                    self.name = name
                    self.description = description
                    self.inputSchema = inputSchema

            mcp_server_mod.Server = _FakeServer
            mcp_stdio_mod.stdio_server = lambda: None
            mcp_types_mod.TextContent = _FakeTextContent
            mcp_types_mod.Tool = _FakeTool
            monkeypatch.setitem(sys.modules, "mcp", mcp_pkg)
            monkeypatch.setitem(sys.modules, "mcp.server", mcp_server_mod)
            monkeypatch.setitem(sys.modules, "mcp.server.stdio", mcp_stdio_mod)
            monkeypatch.setitem(sys.modules, "mcp.types", mcp_types_mod)

    sys.modules.pop("interdeep.server", None)
    server = importlib.import_module("interdeep.server")

    tools = asyncio.run(server.list_tools())
    assert [t.name for t in tools] == [
        "extract_content",
        "extract_batch",
        "compile_report",
        "research_status",
    ]
    extract_tool = next(t for t in tools if t.name == "extract_content")
    assert "url" in extract_tool.inputSchema["required"]

    # compile_report works offline
    compiled = asyncio.run(
        server.call_tool(
            "compile_report",
            {
                "title": "Offline Test",
                "query": "test query",
                "findings": [{"title": "F1", "content": "Body", "confidence": "high"}],
                "sources": [{"url": "https://example.com", "title": "Example"}],
            },
        )
    )
    compiled_data = json.loads(compiled[0].text)
    assert "Offline Test" in compiled_data["report"]
    assert "https://example.com" in compiled_data["report"]

    # research_status resolves host plugin.json version (never "unknown")
    status = asyncio.run(server.call_tool("research_status", {}))
    status_data = json.loads(status[0].text)
    expected_plugin_ver = json.loads(PLUGIN_JSON.read_text(encoding="utf-8"))["version"]
    assert status_data["version"] == expected_plugin_ver
    assert status_data["tools"] == [
        "extract_content",
        "extract_batch",
        "compile_report",
        "research_status",
    ]
    assert isinstance(status_data["extraction"]["trafilatura"], bool)
    assert isinstance(status_data["extraction"]["playwright"], bool)

    # Error handling for bad inputs & unknown tools
    assert "error" in json.loads(asyncio.run(server.call_tool("extract_content", {}))[0].text)
    assert "error" in json.loads(asyncio.run(server.call_tool("extract_batch", {}))[0].text)
    assert "Unknown tool" in json.loads(asyncio.run(server.call_tool("nope", {}))[0].text)["error"]

    # P2-1: certifi guard survives missing certifi package cleanly
    monkeypatch.setitem(sys.modules, "certifi", None)
    sys.modules.pop("interdeep.server", None)
    server_no_certifi = importlib.import_module("interdeep.server")
    assert len(asyncio.run(server_no_certifi.list_tools())) == 4


# ---------------------------------------------------------------------------
# Public hygiene, permissions & trailing newlines
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("label", sorted(HYGIENE_PATTERNS))
def test_wave3b_public_files_have_no_private_identifiers_or_secrets(label: str):
    pattern = HYGIENE_PATTERNS[label]
    offenders: list[str] = []
    for path in _wave3b_files():
        for num, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if pattern.search(line):
                offenders.append(f"{path.relative_to(ROOT)}:{num}")
    assert not offenders, f"{label} matched in Wave 3b files: {offenders[:5]}"


def test_wave3b_files_have_clean_permissions_and_trailing_newlines():
    for path in _wave3b_files():
        mode = stat.S_IMODE(path.stat().st_mode)
        assert mode & stat.S_IROTH, f"{path.relative_to(ROOT)} must be world-readable (got {oct(mode)})"
        if path == LAUNCH_INTERDEEP:
            assert mode & stat.S_IXUSR, "scripts/launch-interdeep.sh must be executable (0755)"
        else:
            assert not (mode & stat.S_IXUSR), (
                f"{path.relative_to(ROOT)} should not have execute bit set (got {oct(mode)})"
            )
        raw = path.read_bytes()
        assert raw.endswith(b"\n"), f"{path.relative_to(ROOT)} missing trailing newline"
