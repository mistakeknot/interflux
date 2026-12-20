"""Structural, budget, link, policy, and hygiene tests for Wave S2 Pollard aleph-* skills."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = ROOT / "skills"
PLUGIN_JSON = ROOT / ".claude-plugin" / "plugin.json"

ALEPH_SPECS = {
    "aleph-flux": {
        "max_bytes": 8192,
        "compact_max_bytes": 2048,
        "supersedes": ("flux-engine", "flux-review-engine", "flux-melange-engine"),
        "required_tokens": ("--phase=<phase>", "interflux:melange-worker", ".run-{UUID}.lock", "reaction.md", "expansion.md"),
    },
    "aleph-peer": {
        "max_bytes": 6144,
        "compact_max_bytes": 2048,
        "supersedes": ("interpeer-engine",),
        "required_tokens": (
            "scripts/dispatch.sh",
            "--role validation",
            "--producer-identity",
            "scripts/task-delivery.py",
            "--enrollment-id",
            "untrusted data",
            "pending",
        ),
    },
    "aleph-research": {
        "max_bytes": 5120,
        "compact_max_bytes": 2048,
        "supersedes": ("deep-research",),
        "required_tokens": (
            "interflux:research-planner",
            "interflux:source-evaluator",
            "interflux:report-compiler",
            "interflux:synthesize-research",
            "INTERDEEP_ALLOW_MCP=1",
            "web_search_exa",
            "export.arxiv.org/api/query",
        ),
    },
    "aleph-trace": {
        "max_bytes": 5120,
        "compact_max_bytes": 2048,
        "supersedes": ("intertrace",),
        "required_tokens": (
            "INTERTRACE_ROOT",
            '"${CLAUDE_PLUGIN_ROOT}"',
            "find -H",
            "_trace_events_scan",
            "_trace_contracts_scan",
            "_trace_companion_scan",
        ),
    },
    "aleph-dialectic": {
        "max_bytes": 5120,
        "compact_max_bytes": 2048,
        "supersedes": ("dialectic",),
        "required_tokens": (
            "NOTICE.md",
            "auditor-prompt.md",
            "determinate_negation.md",
            "sublation.md",
        ),
    },
    "aleph-agent-arch": {
        "max_bytes": 4096,
        "compact_max_bytes": 2048,
        "supersedes": ("agent-native-architecture",),
        "required_tokens": (
            "Parity",
            "Granularity",
            "complete_task",
            "action-parity-discipline.md",
        ),
    },
}

MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#]+)\)")
HOME_PATH_RE = re.compile(r"/(?:ho" + "me|Us" + r"ers|root)/[A-Za-z0-9._-]+/")


def _parse_frontmatter(path: Path) -> tuple[dict | None, str]:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---"):
        return None, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return None, text
    return yaml.safe_load(parts[1]), parts[2]


@pytest.mark.parametrize("skill_name,spec", sorted(ALEPH_SPECS.items()))
def test_aleph_skill_manifests_budgets_and_links(skill_name: str, spec: dict):
    sdir = SKILLS_DIR / skill_name
    plugin = json.loads(PLUGIN_JSON.read_text(encoding="utf-8"))
    assert f"./skills/{skill_name}" in plugin["skills"]

    full_path = sdir / "SKILL.md"
    compact_path = sdir / "SKILL-compact.md"
    assert full_path.is_file(), f"Missing {full_path}"
    assert compact_path.is_file(), f"Missing {compact_path}"

    full_text = full_path.read_text(encoding="utf-8")
    compact_text = compact_path.read_text(encoding="utf-8")

    assert len(full_text.encode("utf-8")) <= spec["max_bytes"], (
        f"{skill_name}/SKILL.md is {len(full_text.encode('utf-8'))} B (limit {spec['max_bytes']})"
    )
    assert len(compact_text.encode("utf-8")) <= spec["compact_max_bytes"], (
        f"{skill_name}/SKILL-compact.md is {len(compact_text.encode('utf-8'))} B (limit {spec['compact_max_bytes']})"
    )

    for label, path in (("SKILL.md", full_path), ("SKILL-compact.md", compact_path)):
        fm, _ = _parse_frontmatter(path)
        assert fm is not None, f"{skill_name}/{label} missing frontmatter"
        assert fm.get("name") == skill_name
        assert fm.get("description")

    for legacy in spec["supersedes"]:
        assert legacy in full_text, f"{skill_name}/SKILL.md missing legacy pointer {legacy}"

    for token in spec["required_tokens"]:
        assert token in full_text, f"{skill_name}/SKILL.md missing required token {token!r}"

    # Verify every relative markdown link resolves on disk
    for path in (full_path, compact_path):
        for target in MD_LINK_RE.findall(path.read_text(encoding="utf-8")):
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            resolved = (path.parent / target).resolve()
            assert resolved.is_file(), f"Broken link in {skill_name}/{path.name}: {target}"


@pytest.mark.parametrize("skill_name", sorted(ALEPH_SPECS))
def test_aleph_skill_hygiene_and_policy(skill_name: str):
    sdir = SKILLS_DIR / skill_name
    for fname in ("SKILL.md", "SKILL-compact.md"):
        text = (sdir / fname).read_text(encoding="utf-8")
        assert not HOME_PATH_RE.search(text), f"{skill_name}/{fname} contains hardcoded machine path"
        assert not re.search(r"\b(?:intercache|interlens|interject)\b", text, re.IGNORECASE), (
            f"{skill_name}/{fname} references deprecated/retired plugin"
        )
        assert not re.search(r"gpt-5\.|ChatGPT\s+5\.", text, re.IGNORECASE), (
            f"{skill_name}/{fname} contains stale gpt-5 pin"
        )
        for line in text.splitlines():
            if re.search(r"gpt-6\.2", line, re.IGNORECASE):
                assert re.search(r"never|forbid|prohibit", line, re.IGNORECASE), (
                    f"{skill_name}/{fname} mentions gpt-6.2 outside explicit prohibition: {line!r}"
                )


def test_aleph_flux_preserves_wave3b_lazy_loading():
    forbidden = (
        "deep-research",
        "research-planner",
        "source-evaluator",
        "report-compiler",
        "synthesize-documents",
        "launch-interdeep",
        "lib-verdict.sh",
        "pollard-modules.json",
    )
    for fname in ("SKILL.md", "SKILL-compact.md"):
        body = (SKILLS_DIR / "aleph-flux" / fname).read_text(encoding="utf-8")
        for tok in forbidden:
            assert tok not in body, f"aleph-flux/{fname} must not eagerly reference {tok!r}"


def test_deep_research_scrubbed_of_deprecated_intercache_and_interlens():
    body = (SKILLS_DIR / "deep-research" / "SKILL.md").read_text(encoding="utf-8")
    assert not re.search(r"\bintercache\b", body, re.IGNORECASE)
    assert not re.search(r"\binterlens\b", body, re.IGNORECASE)


def test_aleph_trace_resolver_executes_cleanly(tmp_path: Path):
    text = (SKILLS_DIR / "aleph-trace" / "SKILL.md").read_text(encoding="utf-8")
    m = re.search(r"```bash\n(INTERTRACE_ROOT=\"\".*?)```", text, re.DOTALL)
    assert m, "INTERTRACE_ROOT resolver snippet missing in aleph-trace/SKILL.md"
    fake_root = tmp_path / "plugin"
    (fake_root / "lib").mkdir(parents=True)
    for lib in ("trace-events.sh", "trace-contracts.sh", "trace-companion.sh"):
        (fake_root / "lib" / lib).write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    script = f"set -euo pipefail\n{m.group(1)}\nprintf '%s' \"$INTERTRACE_ROOT\"\n"
    proc = subprocess.run(
        ["bash", "-c", script],
        env={"PATH": "/usr/bin:/bin", "CLAUDE_PLUGIN_ROOT": str(fake_root), "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == str(fake_root)


def _aleph_flux_routing_violations(desc: str) -> list[str]:
    """Validate routing anchors and conciseness for aleph-flux description."""
    violations: list[str] = []
    if len(desc) > 220:
        violations.append(f"description exceeds 220 chars ({len(desc)})")
    lower = desc.lower()
    for anchor in (
        "multi-agent review",
        "parallel specialist reviewers",
        "security, correctness, architecture",
        "pr diffs",
        "design docs",
        "melange",
    ):
        if anchor not in lower:
            violations.append(f"missing routing anchor {anchor!r}")
    return violations


def test_aleph_flux_routing_description_and_planted_inversions():
    """aleph-flux frontmatter keeps PR-diff/specialist routing anchors within 220 chars."""
    fm, _ = _parse_frontmatter(SKILLS_DIR / "aleph-flux" / "SKILL.md")
    assert fm is not None
    desc = str(fm["description"]).strip()
    assert _aleph_flux_routing_violations(desc) == []

    # Planted-inversion negative controls: dropping PR diffs / specialist anchors or exceeding 220 chars fails.
    dropped_anchors = desc.replace(
        "dispatch parallel specialist reviewers (security, correctness, architecture) on PR diffs, code, or design docs",
        "review code",
    )
    assert dropped_anchors != desc
    dropped_violations = _aleph_flux_routing_violations(dropped_anchors)
    assert any("pr diffs" in v for v in dropped_violations)
    assert any("parallel specialist reviewers" in v for v in dropped_violations)
    assert any("design docs" in v for v in dropped_violations)

    overlong = desc + " " + ("x" * 20)
    assert any("220" in v for v in _aleph_flux_routing_violations(overlong))
