"""On ship-class files, no review tells the user that the work is safe."""

import re

import pytest

LINE = "**Not a safety sign-off.**"


@pytest.fixture(scope="module")
def text(project_root):
    return lambda path: (project_root / "skills" / path).read_text()


def test_the_rule_comes_before_anything_is_shown(text):
    synthesize = text("flux-engine/phases/synthesize.md")
    rule = synthesize.index('### Sensitive files: never say "safe"')
    assert synthesize.index("### Step 3.1") < rule < synthesize.index("### Step 3.2:")
    section = synthesize[rule:synthesize.index("### Step 3.2:")]
    for part in ("in **every** run, whoever finished", "`no blocking problems found`", "`summary.md`",
                 LINE + " Finished:", "Did not finish:", "your own Step 3.1 check", "If `fd-safety` was not launched"):
        assert part in section, part


def test_every_place_that_shows_a_verdict_follows_it(text):
    synthesize = text("flux-engine/phases/synthesize.md")
    assert re.search(r"display this immediately\. For ship-class inputs, first apply § Sensitive files", synthesize)
    assert '"no blocking problems found" instead of "safe"' in synthesize
    assert 'For ship-class inputs, add: "This is not a safety sign-off."' in synthesize


def test_the_combined_report_follows_it(text):
    tracks = text("flux-review-engine/phases/track-synthesis.md")
    prompt, output = tracks.split("## Output", 1)
    assert 'The strongest statement allowed is "no blocking problems found".' in prompt
    assert LINE + " Safety reviewer finished in:" in output
    assert 'belongs under "Did not finish in"' in output
    report = text("flux-review-engine/SKILL.md").split("## Step 5: Report", 1)[1]
    assert report.index("Not a safety sign-off") < report.index("Multi-track review complete")


def test_a_failed_agent_is_reported_and_not_skipped_as_foreign(text):
    section = text("flux-engine/phases/shared-contracts.md").split("## Error Stub Format", 1)[1]
    stub = re.search(r"```\n(.*?)```", section, re.S).group(1)
    assert stub.startswith("<!-- run-uuid: {RUN_UUID} -->\n\n### Findings Index\nVerdict: error\n")
