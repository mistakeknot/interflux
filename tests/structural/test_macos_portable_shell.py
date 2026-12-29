"""Shell scripts must also work with the tools macOS ships, not only with GNU ones.

The event tracer once used a GNU-only sed pattern: on macOS it matched nothing and reported
"no events" without an error. CI runs on Linux, so only a check of the text can catch that there.
"""

import re
import subprocess
from pathlib import Path

import pytest

from .test_pre_commit_secret_scan import _waiver_env

ROOT = Path(__file__).resolve().parents[2]

GNU_ONLY = {
    "sed \\? \\+ \\| in a basic pattern": re.compile(r"\bsed\b(?!\s+-[a-zA-Z]*E).*\\[?+|]"),
    "sed -r": re.compile(r"\bsed\s+-[a-zA-Z]*r\b"),
    "grep -P": re.compile(r"\bgrep\s+(-\S+\s+)*-[a-zA-Z]*P"),
    "mktemp --suffix": re.compile(r"\bmktemp\s+--"),
    "realpath -m": re.compile(r"\brealpath\s+-"),
    "readlink -f": re.compile(r"\breadlink\s+-f"),
    "stat -c": re.compile(r"\bstat\s+-c"),
    "date -d": re.compile(r"\bdate\s+(-u\s+)?(-d|--date)\b"),
}


def gnu_only_uses(text: str) -> list[str]:
    found = []
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        for name, pattern in GNU_ONLY.items():
            if not pattern.search(line):
                continue
            # `date -d` is fine when the script falls back to BSD date.
            if name == "date -d" and re.search(r"\bdate -j\b", text):
                continue
            found.append(f"{number}: {name}: {line.strip()}")
    return found


def shell_files() -> list[Path]:
    files = [p for d in ("lib", "scripts", "hooks") for p in (ROOT / d).rglob("*.sh")]
    # ci-checks.sh runs only inside the Linux CI guest.
    return sorted(p for p in files if p.name != "ci-checks.sh")


def test_shell_scripts_use_no_gnu_only_commands():
    files = shell_files()
    assert len(files) > 10
    problems = [f"{p.relative_to(ROOT)}:{use}" for p in files for use in gnu_only_uses(p.read_text(encoding="utf-8"))]
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize(
    "line",
    [
        r"""x=$(sed -n 's/emit "\?\([a-z]*\)"\?.*/\1/p')""",
        "id=$(echo x | grep -oP 'iv-[a-z]+')",
        "t=$(mktemp --suffix=-a.json)",
        'p=$(realpath -m "$f")',
        'm=$(stat -c "%a" "$f")',
        'e=$(date -u -d "$day" +%s)',
    ],
)
def test_check_catches_each_known_fault(line):
    assert gnu_only_uses(line)


@pytest.mark.parametrize("day,ok", [("2099-02-28", True), ("2099-02-31", False), ("2099-13-01", False)])
def test_waiver_check_rejects_impossible_dates(tmp_path, day, ok):
    work = tmp_path / "workspace"
    work.mkdir()
    marker = ":".join(("gitleaks", "allow"))
    (work / "a.txt").write_text(f"x # {marker} reason=test owner=me expires={day}\n", encoding="utf-8")
    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "validate-gitleaks-waivers.sh")],
        cwd=work,
        env=_waiver_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert (result.returncode == 0) is ok, result.stdout + result.stderr
    assert ("invalid expires date" in result.stdout) is not ok
    if ok:
        assert "1 waiver line(s) checked" in result.stdout
