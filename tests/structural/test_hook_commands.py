"""Hook commands must be complete in the "command" string itself."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _commands(value):
    """Every object in value that has a "command"."""
    if isinstance(value, dict):
        if "command" in value:
            yield value
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            yield from _commands(item)


def test_hooks_do_not_depend_on_args():
    # Not every host reads "args" in hooks; run each hook as one command string.
    hooks = list(_commands(json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]))
    assert hooks
    for hook in hooks:
        assert not hook.get("args"), hook


def test_every_hook_command_names_a_script_that_exists():
    claude = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]
    kimi = json.loads((ROOT / "kimi.plugin.json").read_text()).get("hooks", [])
    assert kimi
    for hook in [*_commands(claude), *_commands(kimi)]:
        script = re.search(r'"\$\{(?:CLAUDE|KIMI)_PLUGIN_ROOT\}/([^"$]+)"', hook["command"])
        assert script, hook
        assert (ROOT / script.group(1)).is_file(), hook


def test_redaction_hook_still_guards_every_write():
    entries = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]["PreToolUse"]
    assert entries == [{
        "matcher": "Write|Edit|MultiEdit|Bash",
        "hooks": [{
            "type": "command",
            "command": '/bin/bash "${CLAUDE_PLUGIN_ROOT}/hooks/redact-melange-write.sh"',
        }],
    }]


def test_kimi_does_not_claim_the_redaction_hook():
    # Kimi names the file "path" and ignores "updatedInput", so this hook can't
    # clean a write there. Leave it out until it can, also when regenerating.
    hooks = json.loads((ROOT / "kimi.plugin.json").read_text())["hooks"]
    assert [(h["event"], h["command"]) for h in hooks] == [
        ("SessionStart", 'bash "${KIMI_PLUGIN_ROOT}/hooks/session-start.sh"'),
        ("SessionStart", 'bash "${KIMI_PLUGIN_ROOT}/hooks/write-capabilities.sh"'),
    ]
