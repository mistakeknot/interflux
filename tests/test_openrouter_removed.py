"""Regression test ensuring the openrouter-dispatch MCP server is completely removed."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_openrouter_dispatch_is_removed() -> None:
    for manifest_rel in (".claude-plugin/plugin.json", "kimi.plugin.json"):
        manifest = json.loads((ROOT / manifest_rel).read_text(encoding="utf-8"))
        assert "openrouter-dispatch" not in manifest.get("mcpServers", {}), (
            f"{manifest_rel} still lists openrouter-dispatch under mcpServers"
        )
        assert "openrouter-dispatch" not in manifest.get("description", ""), (
            f"{manifest_rel} description still mentions openrouter-dispatch"
        )

    assert not (ROOT / "mcp-servers" / "openrouter-dispatch").exists(), (
        "mcp-servers/openrouter-dispatch directory still exists"
    )
    assert not (ROOT / "scripts" / "launch-openrouter.sh").exists(), (
        "scripts/launch-openrouter.sh still exists"
    )

    offenders: list[str] = []
    pattern = re.compile(r"openrouter-dispatch", re.IGNORECASE)
    for subdir in ("skills", "commands", "agents", "hooks", "scripts"):
        base = ROOT / subdir
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            if pattern.search(text):
                offenders.append(str(path.relative_to(ROOT)))

    assert not offenders, (
        f"Active plugin directories still reference openrouter-dispatch: {offenders}"
    )
