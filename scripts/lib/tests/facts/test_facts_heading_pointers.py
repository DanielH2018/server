"""The heading pointer: a doc's path in backticks, then the name of one part of it in italics."""

import pytest

from lib.facts.citations import heading_pointers, names_a_part


@pytest.mark.parametrize(
    "text,expected",
    [
        (
            "see `docs/deploy/landing/landing.md`, *Reading the verdict*",
            [("docs/deploy/landing/landing.md", "Reading the verdict")],
        ),
        (
            "`docs/recovery/break-glass.md`'s *The age keys* has it",
            [("docs/recovery/break-glass.md", "The age keys")],
        ),
        (
            "`docs/deploy/landing/landing.md` → *After a PR Merges*",
            [("docs/deploy/landing/landing.md", "After a PR Merges")],
        ),
        (
            "the rule (`docs/deploy/landing/landing.md`,\n  *A heading that\n  wraps*).",
            [("docs/deploy/landing/landing.md", "A heading that\n  wraps")],
        ),
        (
            "`docs/deploy/landing/landing.md` (*Tiers*)",
            [("docs/deploy/landing/landing.md", "Tiers")],
        ),
    ],
)
def test_a_heading_pointer_is_clean(text, expected):
    assert heading_pointers(text) == expected


_PARTS = """# Landing

## Reading the `VERDICT:` line
The prose mentions a soak window.

- **Which landings wait on promotion.** A lead-in, not a heading.
"""


@pytest.mark.parametrize("part", ["a soak window", "Reading the tea leaves"])
def test_prose_and_missing_text_name_no_part(part):
    assert not names_a_part(part, _PARTS)
