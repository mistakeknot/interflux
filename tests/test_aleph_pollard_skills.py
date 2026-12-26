"""Structural, budget, forwarding, content-preservation, link, policy, and hygiene tests for Pollard's four consolidated skills."""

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

PRE_MERGE_COMMIT = "e05ab9e"

PRIMARY_SKILLS = {
    "pollard-brief": {
        "max_bytes": 10240,
        "max_desc_chars": 240,
        "modes": (),
        "required_files": ("references/cli-procedures.md",),
    },
    "pollard-review": {
        "max_bytes": 10240,
        "max_desc_chars": 240,
        "modes": ("flux", "trace", "agent-native"),
        "required_files": ("modes/flux.md", "modes/trace.md", "modes/agent-native.md"),
    },
    "pollard-research": {
        "max_bytes": 8192,
        "max_desc_chars": 240,
        "modes": (),
        "required_files": (),
    },
    "pollard-peer": {
        "max_bytes": 8192,
        "max_desc_chars": 240,
        "modes": ("peer", "dialectic"),
        "required_files": ("modes/peer.md", "modes/dialectic.md"),
    },
}

FLUX_ENGINES = ("flux-engine", "flux-review-engine", "flux-melange-engine")

FORWARDING_SKILLS = {
    "aleph-flux": ("pollard-review", "flux"),
    "aleph-trace": ("pollard-review", "trace"),
    "aleph-agent-arch": ("pollard-review", "agent-native"),
    "aleph-research": ("pollard-research", None),
    "aleph-peer": ("pollard-peer", "peer"),
    "aleph-dialectic": ("pollard-peer", "dialectic"),
    "intertrace": ("pollard-review", "trace"),
    "agent-native-architecture": ("pollard-review", "agent-native"),
    "deep-research": ("pollard-research", None),
    "interpeer-engine": ("pollard-peer", "peer"),
    "dialectic": ("pollard-peer", "dialectic"),
}

LONG_GUIDE_DIRS = (
    "dialectic",
    "agent-native-architecture",
    "interpeer-engine",
    "intertrace",
    "deep-research",
)

MODE_REQUIRED_TOKENS = {
    "pollard-review/modes/flux.md": (
        "--phase=<phase>",
        "pollard:melange-worker",
        ".run-{UUID}.lock",
        "reaction.md",
        "expansion.md",
    ),
    "pollard-review/modes/trace.md": (
        "INTERTRACE_ROOT",
        '"${CLAUDE_PLUGIN_ROOT}"',
        "find -H",
        "_trace_events_scan",
        "_trace_contracts_scan",
        "_trace_companion_scan",
        "GUIDE.md",
    ),
    "pollard-review/modes/agent-native.md": (
        "Parity",
        "Granularity",
        "complete_task",
        "action-parity-discipline.md",
        "GUIDE.md",
    ),
    "pollard-research/SKILL.md": (
        "pollard:research-planner",
        "pollard:source-evaluator",
        "pollard:report-compiler",
        "pollard:synthesize-research",
        "INTERDEEP_ALLOW_MCP=1",
        "web_search_exa",
        "export.arxiv.org/api/query",
        "GUIDE.md",
    ),
    "pollard-peer/modes/peer.md": (
        "scripts/dispatch.sh",
        "--role validation",
        "--producer-identity",
        "scripts/task-delivery.py",
        "--enrollment-id",
        "untrusted data",
        "pending",
        "GUIDE.md",
    ),
    "pollard-peer/modes/dialectic.md": (
        "NOTICE.md",
        "auditor-prompt.md",
        "determinate_negation.md",
        "sublation.md",
        "GUIDE.md",
    ),
}

# Pinned headings & key rule lines from all 12 pre-merge skills (enforced even in shallow clones).
PINNED_PRESERVED_LINES = (
    "## Portable Reasoning Contract",
    "## Mode Selection",
    "## Core Workflow (`drive` Mode)",
    "## Multi-Track (`review`) & Closed-Loop (`melange`) Rules",
    "## Step 1: Resolve Bead or Git Range to Changed Files",
    "## Step 2: Resolve `INTERTRACE_ROOT` & Run Deterministic Tracers",
    "## Step 3: Rank & Report Findings",
    "## Five Core Principles",
    "## Workflow & Lazy Topic Router",
    "## Architecture Review Checklist",
    "## Depth Modes",
    "## Five-Phase Protocol",
    "## Output Contract",
    "## Policy & Dispatch Invariants",
    "## Mode Workflows",
    "## Core Principles",
    "## Seven-Phase Protocol",
    "## Lazy References",
    "## Two-Stage `5C` Posture (Primary Workflow)",
    "## Mapping the Five Pollard Workflows",
    "## Step-by-Step Procedure",
    "## Hard Invariants",
    "## When to Use This Skill",
    "## Core Concepts",
    "## Why Now",
    "## Mode: quick",
    "## Step 1: Resolve Bead to Changed Files",
    "## Companion Plugins & Folded Modules",
    "Foundational or consequential plans require an independent frontier model from another provider family.",
    "Never select or fall back to forbidden `gpt-6.2*` models, and never substitute a cached dispatcher or self-review.",
    "Orchestrator ONLY — NEVER delegate",
    "Safety floors: `fd-safety` and `fd-correctness` never go below sonnet.",
)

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


def _strip_frontmatter(text: str) -> str:
    if not text.startswith("---"):
        return text
    parts = text.split("---", 2)
    return parts[2] if len(parts) >= 3 else text


# ---------------------------------------------------------------------------
# Four consolidated skills: existence, budgets, descriptions, modes, rules
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("skill_name,spec", sorted(PRIMARY_SKILLS.items()))
def test_four_primary_skills_exist_within_size_and_description_limits(skill_name: str, spec: dict):
    sdir = SKILLS_DIR / skill_name
    plugin = json.loads(PLUGIN_JSON.read_text(encoding="utf-8"))
    assert f"./skills/{skill_name}" in plugin["skills"]

    skill_md = sdir / "SKILL.md"
    assert skill_md.is_file(), f"Missing {skill_md}"
    raw = skill_md.read_bytes()
    assert len(raw) <= spec["max_bytes"], (
        f"{skill_name}/SKILL.md is {len(raw)} B (limit {spec['max_bytes']})"
    )

    fm, body = _parse_frontmatter(skill_md)
    assert isinstance(fm, dict), f"{skill_name}/SKILL.md missing frontmatter"
    assert fm.get("name") == skill_name
    assert not fm.get("disable-model-invocation"), f"{skill_name} must remain visible"

    desc = str(fm.get("description") or "").strip()
    assert desc, f"{skill_name}/SKILL.md missing description"
    assert "\n" not in desc, f"{skill_name}/SKILL.md description must be single-line"
    assert len(desc) <= spec["max_desc_chars"], (
        f"{skill_name}/SKILL.md description is {len(desc)} chars (limit {spec['max_desc_chars']})"
    )

    for rel in spec["required_files"]:
        assert (sdir / rel).is_file(), f"Missing {skill_name}/{rel}"

    if spec["modes"]:
        assert "read" in body.lower() and "mode" in body.lower(), (
            f"{skill_name}/SKILL.md must instruct reading the selected mode file before starting"
        )
        for mode in spec["modes"]:
            assert f"modes/{mode}.md" in body, f"{skill_name}/SKILL.md missing link to modes/{mode}.md"


@pytest.mark.parametrize("rel_path,tokens", sorted(MODE_REQUIRED_TOKENS.items()))
def test_consolidated_mode_files_preserve_required_tokens(rel_path: str, tokens: tuple[str, ...]):
    text = (SKILLS_DIR / rel_path).read_text(encoding="utf-8")
    for token in tokens:
        assert token in text, f"{rel_path} missing required token {token!r}"


# Each job the skill covers, in the plain words an agent would match on:
# several reviewers, large targets, cross-module gap tracing, agent parity.
PLAIN_REVIEW_ANCHORS = (
    "several specialist reviewers",
    "large change",
    "new event or changed contract",
    "ai agents can do what users can",
)


def _pollard_review_routing_violations(desc: str) -> list[str]:
    """Validate pollard-review description boundaries and conciseness."""
    violations: list[str] = []
    if len(desc) > 240:
        violations.append(f"description exceeds 240 chars ({len(desc)})")
    lower = desc.lower()
    if "small pr" not in lower:
        violations.append("must exclude small PRs (belongs to code-review-discipline)")
    if "review comment" not in lower:
        violations.append("must exclude answering review comments")
    for anchor in PLAIN_REVIEW_ANCHORS:
        if anchor not in lower:
            violations.append(f"missing routing anchor {anchor!r}")
    return violations


def test_pollard_review_routing_description_and_planted_inversions():
    """pollard-review description claims multi-reviewer / large changes and excludes small PRs / comment replies."""
    fm, _ = _parse_frontmatter(SKILLS_DIR / "pollard-review" / "SKILL.md")
    assert fm is not None
    desc = str(fm["description"]).strip()
    assert _pollard_review_routing_violations(desc) == []

    # Planted-inversion negative controls
    no_small_pr_guard = re.sub(r"Not for small PRs.*", "", desc).strip()
    violations = _pollard_review_routing_violations(no_small_pr_guard)
    assert any("small pr" in v.lower() for v in violations)
    assert any("review comment" in v.lower() for v in violations)

    for anchor in PLAIN_REVIEW_ANCHORS:
        without = re.sub(re.escape(anchor), "", desc, flags=re.IGNORECASE)
        assert _pollard_review_routing_violations(without) == [
            f"missing routing anchor {anchor!r}"
        ]

    overlong = desc + " " + ("x" * 40)
    assert any("240" in v for v in _pollard_review_routing_violations(overlong))


# ---------------------------------------------------------------------------
# 11 forwarding skills & 5 long GUIDE.md files & 3 shortened flux engines
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("old_name,target_info", sorted(FORWARDING_SKILLS.items()))
def test_forwarding_skills_visible_short_and_target_existing_skill_and_mode(
    old_name: str, target_info: tuple[str, str | None]
):
    target_skill, target_mode = target_info
    plugin = json.loads(PLUGIN_JSON.read_text(encoding="utf-8"))
    assert f"./skills/{old_name}" in plugin["skills"], f"{old_name} missing from plugin.json"

    skill_md = SKILLS_DIR / old_name / "SKILL.md"
    assert skill_md.is_file(), f"Missing forwarding skill {skill_md}"
    fm, body = _parse_frontmatter(skill_md)
    assert isinstance(fm, dict), f"{old_name}/SKILL.md missing frontmatter"
    assert fm.get("name") == old_name
    assert "disable-model-invocation" not in fm, (
        f"{old_name}/SKILL.md must stay visible (no disable-model-invocation)"
    )

    desc = str(fm.get("description") or "").strip()
    assert desc, f"{old_name}/SKILL.md missing description"
    assert "\n" not in desc, f"{old_name}/SKILL.md description must be one line"
    assert len(desc) <= 70, f"{old_name}/SKILL.md description is {len(desc)} chars (limit 70)"

    assert f"pollard:{target_skill}" in body, f"{old_name} must name pollard:{target_skill}"
    assert (SKILLS_DIR / target_skill / "SKILL.md").is_file(), f"Target skill missing: {target_skill}"
    assert f"../{target_skill}/SKILL.md" in body, f"{old_name} must include fallback ../{target_skill}/SKILL.md"

    if target_mode is not None:
        assert f"`{target_mode}`" in body or f"mode {target_mode}" in body, (
            f"{old_name} must name mode {target_mode!r}"
        )
        assert (SKILLS_DIR / target_skill / "modes" / f"{target_mode}.md").is_file(), (
            f"Target mode file missing: {target_skill}/modes/{target_mode}.md"
        )


@pytest.mark.parametrize("guide_dir", LONG_GUIDE_DIRS)
def test_long_guides_moved_to_guide_md_without_frontmatter(guide_dir: str):
    guide = SKILLS_DIR / guide_dir / "GUIDE.md"
    assert guide.is_file(), f"Missing {guide}"
    text = guide.read_text(encoding="utf-8")
    assert not text.startswith("---\n"), f"{guide} must have frontmatter removed"
    assert len(text.encode("utf-8")) > 4000, f"{guide} looks unexpectedly truncated"


@pytest.mark.parametrize("engine_name", FLUX_ENGINES)
def test_flux_engines_have_short_single_line_descriptions(engine_name: str):
    plugin = json.loads(PLUGIN_JSON.read_text(encoding="utf-8"))
    assert f"./skills/{engine_name}" in plugin["skills"]
    fm, _ = _parse_frontmatter(SKILLS_DIR / engine_name / "SKILL.md")
    assert isinstance(fm, dict) and fm.get("name") == engine_name
    desc = str(fm.get("description") or "").strip()
    assert desc and "\n" not in desc
    assert len(desc) <= 105, f"{engine_name} description should be ~90 chars (got {len(desc)})"


# ---------------------------------------------------------------------------
# Zero content loss across all old slim skills and long guides
# ---------------------------------------------------------------------------


def test_no_content_lost_from_old_slim_skills_and_long_guides():
    """Every heading and every rule line of the old slim skills and long guides survives under skills/."""
    all_skill_md_text = "\n".join(
        p.read_text(encoding="utf-8") for p in sorted(SKILLS_DIR.rglob("*.md"))
    )

    # Always check pinned anchors (works even in shallow clones).
    for expected in PINNED_PRESERVED_LINES:
        assert expected in all_skill_md_text, f"Lost expected content under skills/: {expected!r}"

    # When pre-merge commit is present in git history, exhaustively verify EVERY heading and rule line.
    has_commit = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "--verify", "--quiet", f"{PRE_MERGE_COMMIT}^{{commit}}"],
        capture_output=True,
        text=True,
    ).returncode == 0
    if not has_commit:
        return

    old_skills = (
        "aleph-flux",
        "aleph-trace",
        "aleph-agent-arch",
        "aleph-research",
        "aleph-peer",
        "aleph-dialectic",
        "pollard-brief",
        "dialectic",
        "agent-native-architecture",
        "interpeer-engine",
        "intertrace",
        "deep-research",
    )
    missing: list[tuple[str, str, str]] = []
    for name in old_skills:
        proc = subprocess.run(
            ["git", "-C", str(ROOT), "show", f"{PRE_MERGE_COMMIT}:skills/{name}/SKILL.md"],
            capture_output=True,
            text=True,
            check=True,
        )
        old_body = _strip_frontmatter(proc.stdout)
        for line in old_body.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if re.match(r"^#{2,6}\s+", stripped):
                if stripped not in all_skill_md_text:
                    missing.append((name, "heading", stripped))
            elif re.match(r"^([-*]|\d+\.|>)\s+", stripped):
                if (
                    stripped not in all_skill_md_text
                    and stripped.replace("](../", "](../../") not in all_skill_md_text
                ):
                    missing.append((name, "rule", stripped[:120]))

    assert not missing, f"Lost headings/rule lines from pre-merge skills: {missing[:10]}"


# ---------------------------------------------------------------------------
# Every relative link under skills/ resolves to a file
# ---------------------------------------------------------------------------


def test_every_relative_link_under_skills_resolves_to_a_file():
    """Every relative markdown link under skills/ must resolve to an existing file.

    Excludes external URLs, fragment-only links, placeholder templates ({agent-name}),
    pre-existing monorepo-external contract links in untouched flux-engine/SKILL.md,
    and vendored upstream Oracle docs under skills/interpeer-engine/references/oracle-docs/.
    """
    broken: list[tuple[str, str]] = []
    for md in sorted(SKILLS_DIR.rglob("*.md")):
        rel = md.relative_to(ROOT).as_posix()
        if rel.startswith("skills/interpeer-engine/references/oracle-docs/"):
            continue
        text = md.read_text(encoding="utf-8")
        for target in MD_LINK_RE.findall(text):
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            if "{" in target and "}" in target:
                continue
            if rel == "skills/flux-engine/SKILL.md" and target.startswith("../../../../../docs/contracts/"):
                continue
            resolved = (md.parent / target).resolve()
            if not resolved.is_file():
                broken.append((rel, target))

    assert not broken, f"Broken relative links under skills/: {broken}"


# ---------------------------------------------------------------------------
# Hygiene, lazy loading, resolver execution, and retiring-plugin clean-ups
# ---------------------------------------------------------------------------


def test_consolidated_and_forwarding_skills_hygiene_and_policy():
    targets: list[Path] = []
    for name in (*PRIMARY_SKILLS, *FORWARDING_SKILLS):
        sdir = SKILLS_DIR / name
        for md in sorted(sdir.rglob("*.md")):
            if "oracle-docs" in md.parts:
                continue
            targets.append(md)

    for path in targets:
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(ROOT).as_posix()
        assert not HOME_PATH_RE.search(text), f"{rel} contains hardcoded machine path"
        assert not re.search(r"\b(?:intercache|interlens|interject)\b", text, re.IGNORECASE), (
            f"{rel} references deprecated/retired plugin"
        )
        assert not re.search(r"gpt-5\.|ChatGPT\s+5\.", text, re.IGNORECASE), (
            f"{rel} contains stale gpt-5 pin"
        )
        for line in text.splitlines():
            if re.search(r"gpt-6\.2", line, re.IGNORECASE):
                assert re.search(r"never|forbid|prohibit", line, re.IGNORECASE), (
                    f"{rel} mentions gpt-6.2 outside explicit prohibition: {line!r}"
                )


def test_pollard_review_flux_preserves_wave3b_lazy_loading():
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
    for rel in ("pollard-review/SKILL.md", "pollard-review/modes/flux.md"):
        body = (SKILLS_DIR / rel).read_text(encoding="utf-8")
        for tok in forbidden:
            assert tok not in body, f"{rel} must not eagerly reference {tok!r}"


def test_pollard_review_trace_resolver_executes_cleanly(tmp_path: Path):
    text = (SKILLS_DIR / "pollard-review" / "modes" / "trace.md").read_text(encoding="utf-8")
    m = re.search(r"```bash\n(INTERTRACE_ROOT=\"\".*?)```", text, re.DOTALL)
    assert m, "INTERTRACE_ROOT resolver snippet missing in pollard-review/modes/trace.md"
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


def test_retiring_plugin_cleanups_and_preserved_safety_floor():
    launch = (SKILLS_DIR / "flux-engine" / "phases" / "launch.md").read_text(encoding="utf-8")
    enh = (SKILLS_DIR / "flux-engine" / "references" / "progressive-enhancements.md").read_text(
        encoding="utf-8"
    )
    assert "intertrust" not in launch.lower()
    assert "2.1e" not in launch
    assert "intertrust" not in enh.lower()
    assert "2.1e" not in enh
    assert "fd-safety" in launch and "fd-correctness" in launch and "never go below sonnet" in launch

    trace_contracts = (ROOT / "lib" / "trace-contracts.sh").read_text(encoding="utf-8")
    assert "intermap" not in trace_contracts
    assert "interlock" not in trace_contracts

    agents_md = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "/interpub:release" not in agents_md
    assert "ic publish" in agents_md
