#!/usr/bin/env python3
"""Lazy-loading agent roster resolver for interflux.

Reads only YAML frontmatter headers (stopping at the closing `---` line) and
only for the agent category requested by the current mode/input type, avoiding
eager loading of all 17-18 agent bodies (~75 KB) during triage.

Usage:
    roster-loader.py --mode review --input-type code [--format markdown|json]
    roster-loader.py --mode review --input-type document
    roster-loader.py --mode research
    roster-loader.py --list --category technical|cognitive|research|all
    roster-loader.py --agent fd-safety [--frontmatter-only]
    roster-loader.py --verify-sync
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
AGENTS_DIR = PLUGIN_ROOT / "agents"
REFS_DIR = PLUGIN_ROOT / "skills" / "flux-engine" / "references"

COGNITIVE_AGENTS: frozenset[str] = frozenset(
    {
        "fd-systems",
        "fd-decisions",
        "fd-people",
        "fd-resilience",
        "fd-perception",
    }
)

_TABLE_SEP_RE = re.compile(r"^\|(?:\s*:?-+:?\s*\|)+$")


def read_frontmatter_header(path: Path) -> tuple[dict[str, str], int]:
    """Read ONLY the YAML frontmatter header from an agent .md file.

    Stops reading as soon as the closing `---` delimiter is reached so the
    agent body is never loaded into memory during triage. Returns (fields,
    bytes_read).
    """
    fields: dict[str, str] = {}
    bytes_read = 0
    with path.open("rb") as fh:
        first = fh.readline()
        bytes_read += len(first)
        if first.decode("utf-8", errors="replace").lstrip("\ufeff").strip() != "---":
            return fields, bytes_read
        for raw_line in fh:
            bytes_read += len(raw_line)
            line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
            if line.strip() == "---":
                break
            if ":" not in line or line.startswith((" ", "\t", "#")):
                continue
            key, _, raw_val = line.partition(":")
            key = key.strip()
            val = raw_val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                val = val[1:-1]
            fields[key] = val
    return fields, bytes_read


def short_risk_phrase(risk_addressed: str) -> str:
    """Truncate risk_addressed to the short phrase before the em-dash."""
    if not risk_addressed:
        return "—"
    return risk_addressed.split("—", 1)[0].strip() or "—"


def _classify_review_agent(stem: str) -> str:
    return "cognitive" if stem in COGNITIVE_AGENTS else "technical"


def _candidate_paths_for_category(category: str, agents_dir: Path = AGENTS_DIR) -> list[tuple[str, Path]]:
    """Return (resolved_category, path) pairs ONLY for requested category."""
    results: list[tuple[str, Path]] = []
    if category in ("technical", "cognitive", "review", "all"):
        review_dir = agents_dir / "review"
        if review_dir.is_dir():
            for path in sorted(review_dir.glob("*.md")):
                resolved = _classify_review_agent(path.stem)
                if category in ("review", "all") or resolved == category:
                    results.append((resolved, path))
    if category in ("research", "all"):
        research_dir = agents_dir / "research"
        if research_dir.is_dir():
            for path in sorted(research_dir.glob("*.md")):
                results.append(("research", path))
    return results


def categories_for_invocation(mode: str, input_type: str) -> tuple[str, ...]:
    """Map flux-drive mode + input_type to the minimal required roster categories."""
    m = mode.strip().lower()
    t = input_type.strip().lower()
    if m == "research" or t == "research":
        return ("research",)
    if t in ("document", "doc", "md", "txt", "text", "prd", "plan", "brainstorm", "spec", "strategy"):
        return ("technical", "cognitive")
    # Default for code / diff / directory reviews: technical only (no cognitive, no research)
    return ("technical",)


def load_roster_entries(
    categories: tuple[str, ...],
    *,
    agents_dir: Path = AGENTS_DIR,
) -> tuple[list[dict[str, Any]], int]:
    """Lazily read frontmatter metadata ONLY for agents in `categories`."""
    entries: list[dict[str, Any]] = []
    total_bytes_read = 0
    seen: set[str] = set()

    for category in categories:
        for resolved_cat, path in _candidate_paths_for_category(category, agents_dir):
            if path.stem in seen:
                continue
            seen.add(path.stem)
            fm, nbytes = read_frontmatter_header(path)
            total_bytes_read += nbytes
            name = fm.get("name") or path.stem
            entries.append(
                {
                    "name": name,
                    "category": resolved_cat,
                    "subagent_type": f"interflux:{name}",
                    "model": fm.get("model", ""),
                    "description": fm.get("description", ""),
                    "risk_short": short_risk_phrase(fm.get("risk_addressed", "")),
                    "path": str(path.relative_to(agents_dir.parent)),
                }
            )
    return entries, total_bytes_read


def load_single_agent(
    agent_name: str,
    *,
    frontmatter_only: bool = False,
    agents_dir: Path = AGENTS_DIR,
) -> dict[str, Any]:
    """Lazily load a single named agent on demand without scanning unrelated files."""
    clean = agent_name.strip()
    if not clean or "/" in clean or "\\" in clean or ".." in clean:
        raise ValueError(f"Invalid agent name: {agent_name!r}")

    candidates = [
        ("review", agents_dir / "review" / f"{clean}.md"),
        ("research", agents_dir / "research" / f"{clean}.md"),
        ("worker", agents_dir / f"{clean}.md"),
    ]
    for bucket, path in candidates:
        if path.is_file():
            fm, header_bytes = read_frontmatter_header(path)
            resolved_cat = (
                _classify_review_agent(path.stem)
                if bucket == "review"
                else bucket
            )
            name = fm.get("name") or clean
            subagent_type = f"interflux:{name}"
            payload: dict[str, Any] = {
                "name": name,
                "category": resolved_cat,
                "subagent_type": subagent_type,
                "model": fm.get("model", ""),
                "description": fm.get("description", ""),
                "risk_short": short_risk_phrase(fm.get("risk_addressed", "")),
                "path": str(path.relative_to(agents_dir.parent)),
                "bytes_read": header_bytes,
            }
            if not frontmatter_only:
                content = path.read_text(encoding="utf-8")
                payload["content"] = content
                payload["bytes_read"] = len(content.encode("utf-8"))
            return payload
    raise FileNotFoundError(f"Agent not found: {agent_name}")


def _split_md_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _parse_roster_table(
    ref_text: str,
    filename: str,
) -> tuple[list[str], list[dict[str, str]], list[str]]:
    """Parse the first markdown table in a roster slice into row dicts."""
    lines = ref_text.splitlines()
    errors: list[str] = []
    for idx in range(len(lines) - 1):
        header_line = lines[idx].strip()
        sep_line = lines[idx + 1].strip()
        if not (header_line.startswith("|") and header_line.endswith("|")):
            continue
        if not _TABLE_SEP_RE.match(sep_line):
            continue
        headers = [h.lower() for h in _split_md_row(header_line)]
        rows: list[dict[str, str]] = []
        for row_idx in range(idx + 2, len(lines)):
            raw_row = lines[row_idx].strip()
            if not raw_row.startswith("|"):
                break
            cells = _split_md_row(raw_row)
            if len(cells) != len(headers):
                errors.append(
                    f"{filename}: line {row_idx + 1} has {len(cells)} cells, expected {len(headers)}"
                )
                continue
            rows.append(dict(zip(headers, cells)))
        return headers, rows, errors
    return [], [], [f"{filename}: missing markdown roster table"]


def verify_roster_sync(
    *,
    agents_dir: Path = AGENTS_DIR,
    refs_dir: Path = REFS_DIR,
) -> list[str]:
    """Verify lazy roster markdown slices stay structurally in sync with agent frontmatter."""
    errors: list[str] = []
    slice_map = {
        "technical": refs_dir / "agent-roster.md",
        "cognitive": refs_dir / "roster-cognitive.md",
        "research": refs_dir / "roster-research.md",
    }
    for category, ref_path in slice_map.items():
        if not ref_path.is_file():
            errors.append(f"Missing roster slice: {ref_path}")
            continue
        ref_text = ref_path.read_text(encoding="utf-8")
        headers, rows, parse_errors = _parse_roster_table(ref_text, ref_path.name)
        errors.extend(parse_errors)
        if not headers:
            continue

        required_cols = ["agent", "subagent_type"]
        if category in ("technical", "cognitive"):
            required_cols.append("risk addressed")
        missing_cols = [c for c in required_cols if c not in headers]
        if missing_cols:
            errors.append(
                f"{ref_path.name}: table missing required column(s): {', '.join(missing_cols)}"
            )
            continue

        table_by_agent: dict[str, dict[str, str]] = {}
        for row in rows:
            agent_name = row.get("agent", "").strip("` ")
            if not agent_name:
                errors.append(f"{ref_path.name}: empty Agent cell in roster table")
                continue
            if agent_name in table_by_agent:
                errors.append(f"{ref_path.name}: duplicate row for agent {agent_name!r}")
                continue
            table_by_agent[agent_name] = row

        entries, _ = load_roster_entries((category,), agents_dir=agents_dir)
        disk_by_agent = {e["name"]: e for e in entries}

        missing_in_table = sorted(set(disk_by_agent) - set(table_by_agent))
        extra_in_table = sorted(set(table_by_agent) - set(disk_by_agent))
        for name in missing_in_table:
            errors.append(
                f"{ref_path.name}: missing agent row for on-disk agent {name!r}"
            )
        for name in extra_in_table:
            errors.append(
                f"{ref_path.name}: stale/extra agent row {name!r} has no matching agent .md on disk"
            )

        for name in sorted(set(disk_by_agent) & set(table_by_agent)):
            entry = disk_by_agent[name]
            row = table_by_agent[name]
            row_subagent = row.get("subagent_type", "").strip("` ")
            if row_subagent != entry["subagent_type"]:
                errors.append(
                    f"{ref_path.name}: agent {name!r} has subagent_type {row_subagent!r}, expected {entry['subagent_type']!r}"
                )
            if category in ("technical", "cognitive"):
                row_risk = row.get("risk addressed", "").strip()
                if row_risk != entry["risk_short"]:
                    errors.append(
                        f"{ref_path.name}: agent {name!r} has Risk Addressed {row_risk!r}, expected {entry['risk_short']!r}"
                    )

    cross_ai = refs_dir / "roster-cross-ai.md"
    if not cross_ai.is_file():
        errors.append(f"Missing roster slice: {cross_ai}")
    else:
        cross_text = cross_ai.read_text(encoding="utf-8")
        if not cross_text.strip():
            errors.append(f"{cross_ai.name}: file is empty")
        else:
            cross_headers, cross_rows, cross_parse_errs = _parse_roster_table(
                cross_text, cross_ai.name
            )
            errors.extend(cross_parse_errs)
            oracle_rows = [
                r for r in cross_rows if r.get("agent", "").strip("` ") == "oracle-council"
            ]
            if not cross_headers or not oracle_rows:
                errors.append(
                    f"{cross_ai.name}: missing required 'oracle-council' row in markdown table"
                )
            elif not oracle_rows[0].get("invocation", "").strip():
                errors.append(
                    f"{cross_ai.name}: 'oracle-council' row missing Invocation command"
                )
            for marker in ("oracle --wait", "--write-output"):
                if marker not in cross_text:
                    errors.append(
                        f"{cross_ai.name}: missing required Oracle invocation content {marker!r}"
                    )

    return errors


def _format_markdown(entries: list[dict[str, Any]]) -> str:
    lines = ["| Agent | Category | subagent_type | Model | Risk Addressed |", "|---|---|---|---|---|"]
    for e in entries:
        lines.append(
            f"| {e['name']} | {e['category']} | {e['subagent_type']} | {e['model'] or '—'} | {e['risk_short']} |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Lazy-loading agent roster resolver for interflux")
    parser.add_argument("--mode", choices=("review", "research"), default="review")
    parser.add_argument("--input-type", default="code", help="code|diff|directory|document|text|research")
    parser.add_argument(
        "--list",
        action="store_true",
        help="List roster entries for --category (or --mode/--input-type)",
    )
    parser.add_argument(
        "--category",
        choices=("technical", "cognitive", "research", "review", "all"),
        default=None,
        help="Explicit category override instead of --mode/--input-type",
    )
    parser.add_argument("--agent", default=None, help="Load a single agent on demand by name")
    parser.add_argument("--frontmatter-only", action="store_true", help="With --agent, read frontmatter header only")
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    parser.add_argument("--verify-sync", action="store_true", help="Verify lazy roster reference files match agents/")
    args = parser.parse_args(argv)

    if args.verify_sync:
        errors = verify_roster_sync()
        if errors:
            for err in errors:
                print(f"ERROR: {err}", file=sys.stderr)
            return 1
        print("OK: lazy roster slices in sync with agents/")
        return 0

    if args.agent:
        try:
            payload = load_single_agent(args.agent, frontmatter_only=args.frontmatter_only)
        except (FileNotFoundError, ValueError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        if args.format == "markdown":
            print(payload.get("content") or _format_markdown([payload]))
        else:
            print(json.dumps(payload, indent=2))
        return 0

    categories = (args.category,) if args.category else categories_for_invocation(args.mode, args.input_type)
    entries, bytes_read = load_roster_entries(categories)
    if args.format == "markdown":
        print(_format_markdown(entries))
    else:
        print(
            json.dumps(
                {
                    "categories": list(categories),
                    "count": len(entries),
                    "bytes_read": bytes_read,
                    "agents": entries,
                },
                indent=2,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
