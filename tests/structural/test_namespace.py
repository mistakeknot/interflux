"""Tests to verify pollard namespace is correct (no stale clavain: refs)."""

from pathlib import Path

import pytest


def _scan_files(root: Path, glob_pattern: str = "**/*.md") -> list[tuple[Path, int, str]]:
    """Scan files for stale clavain: references that should be pollard:."""
    stale_patterns = [
        "clavain:review:fd-",
        "clavain:flux-drive",
        "clavain:flux-gen",
        "mcp__plugin_clavain_qmd__",
        "Plugin Agents (clavain)",
    ]
    findings = []
    for path in root.rglob(glob_pattern):
        if "docs/research" in str(path):
            continue  # skip historical archives
        text = path.read_text(encoding="utf-8")
        for i, line in enumerate(text.splitlines(), 1):
            for pattern in stale_patterns:
                if pattern in line:
                    findings.append((path.relative_to(root), i, pattern))
    return findings


def test_no_stale_clavain_refs_in_skills(project_root: Path):
    """No stale clavain: namespace refs in skills/."""
    findings = _scan_files(project_root / "skills")
    assert findings == [], f"Stale clavain: refs found: {findings}"


def test_no_stale_clavain_refs_in_agents(project_root: Path):
    """No stale clavain: namespace refs in agents/."""
    findings = _scan_files(project_root / "agents")
    assert findings == [], f"Stale clavain: refs found: {findings}"


def test_no_stale_clavain_refs_in_commands(project_root: Path):
    """No stale clavain: namespace refs in commands/."""
    findings = _scan_files(project_root / "commands")
    assert findings == [], f"Stale clavain: refs found: {findings}"


def test_agent_roster_uses_pollard_namespace(project_root: Path):
    """Agent roster uses flat pollard:<name> subagent types (no subdir segments)."""
    roster = (project_root / "skills" / "flux-engine" / "references" / "agent-roster.md").read_text()
    assert "pollard:fd-architecture" in roster
    assert "pollard:fd-safety" in roster
    assert "pollard:review:" not in roster
    assert "pollard:research:" not in roster
    assert "Plugin Agents (pollard)" in roster


_FORBIDDEN_SUBDIR_PREFIXES = (
    "pollard:review:",
    "pollard:research:",
    "pollard:modules:",
)


def _scan_forbidden_subdir_segments(root: Path) -> list[tuple[Path, int, str]]:
    """Scan files for subdirectory-qualified pollard:<dir>:<name> agent types.

    Claude Code registers plugin agents strictly as `<plugin>:<frontmatter name>`
    without subdirectory segments (`review/`, `research/`, `modules/`).
    """
    findings: list[tuple[Path, int, str]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for prefix in _FORBIDDEN_SUBDIR_PREFIXES:
                if prefix in line:
                    findings.append((path.relative_to(root), lineno, prefix))
    return findings


@pytest.mark.parametrize("subdir", ["skills", "commands", "agents"])
def test_no_subdir_segments_in_pollard_agent_types(project_root: Path, subdir: str):
    """No pollard:{review,research,modules}:* subagent types in skills/, commands/, or agents/."""
    findings = _scan_forbidden_subdir_segments(project_root / subdir)
    assert findings == [], (
        f"Subdirectory-qualified pollard agent names found in {subdir}/ "
        f"(Claude Code registers agents as pollard:<frontmatter name>): {findings}"
    )


def test_flux_engine_uses_flat_pollard_agent_types(project_root: Path):
    """Flux-engine prompt template and launch guide use flat pollard:<name> types."""
    prompt_tpl = (
        project_root / "skills" / "flux-engine" / "references" / "prompt-template.md"
    ).read_text(encoding="utf-8")
    launch = (
        project_root / "skills" / "flux-engine" / "phases" / "launch.md"
    ).read_text(encoding="utf-8")
    assert "Task(pollard:best-practices-researcher)" in prompt_tpl
    assert "Task(pollard:framework-docs-researcher)" in prompt_tpl
    assert "Task(pollard:learnings-researcher)" in prompt_tpl
    assert "Task(pollard:git-history-analyzer)" in prompt_tpl
    assert "Task(pollard:repo-research-analyst)" in prompt_tpl
    assert "pollard:fd-architecture" in launch


def test_launch_uses_interknow_mcp(project_root: Path):
    """qmd retrieval uses mcp__plugin_interknow_qmd__ prefix (qmd moved to interknow).

    The qmd retrieval protocol was consolidated into
    references/progressive-enhancements.md (launch.md references it)."""
    enh = (project_root / "skills" / "flux-engine" / "references" / "progressive-enhancements.md").read_text()
    assert "mcp__plugin_interknow_qmd__" in enh
    assert "mcp__plugin_clavain_qmd__" not in enh


def test_launch_uses_interknow_collection(project_root: Path):
    """qmd retrieval uses the interknow qmd collection name."""
    enh = (project_root / "skills" / "flux-engine" / "references" / "progressive-enhancements.md").read_text()
    assert '"interknow"' in enh


def test_flux_drive_command_uses_pollard(project_root: Path):
    """flux-drive command references pollard:flux-drive skill."""
    cmd = (project_root / "commands" / "flux-drive.md").read_text()
    assert "pollard:flux-drive" in cmd


def test_flux_drive_command_no_phase_tracking(project_root: Path):
    """flux-drive command does NOT contain lib-gates.sh sourcing."""
    cmd = (project_root / "commands" / "flux-drive.md").read_text()
    assert "lib-gates.sh" not in cmd
