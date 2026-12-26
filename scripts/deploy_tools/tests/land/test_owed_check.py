"""`owed_check`: the check a PR body leaves for after the deploy, read from the body.

Run: uv run pytest scripts/deploy_tools/tests/land/test_owed_check.py
"""

from pathlib import Path

import pytest

from deploy_tools.land_lib.owed_check import LABEL, MAX_CHARS, owed

TEMPLATE = Path(__file__).resolve().parents[4] / ".github" / "pull_request_template.md"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (f"{LABEL} open the page", "open the page"),
        (f"**{LABEL}** open\nthe page\n\n## Blast radius\nx", "open the page"),
        (f"{LABEL}\r\n\r\n1. a\r\n2. b\r\n", "1. a 2. b"),
        (f"{LABEL} a\n\nGenerated with [Claude Code](https://x)", "a"),
        (f"{LABEL} <!-- how -->\n", ""),
        (f"{LABEL} None.", ""),
        ("Proved before the merge: ran it", ""),
    ],
)
def test_the_owed_check_is_the_text_after_its_label(body, expected):
    assert owed(body) == expected


def test_a_long_check_is_cut_and_points_at_the_body():
    text = owed(f"{LABEL} {'a' * (MAX_CHARS + 1)}")
    assert text.startswith("a" * MAX_CHARS + "…") and "PR body" in text


def test_the_template_carries_the_label_and_owes_nothing_unfilled():
    template = TEMPLATE.read_text()
    assert owed(template) == ""
    assert owed(template.replace(f"{LABEL}**", f"{LABEL}** open the page", 1)) == (
        "open the page"
    )
