"""The `docs/...md` mention grammar the dead-mention census row reads."""

import pytest

from lib.facts.citations import docs_path_mentions


@pytest.mark.parametrize(
    "line,expected",
    [
        (
            "see `docs/deploy/landing/landing.md` first",
            ["docs/deploy/landing/landing.md"],
        ),
        ("# per docs/deploy/landing/landing.md.", ["docs/deploy/landing/landing.md"]),
        ("[ADR](docs/adr/0001-mkdocs.md#status)", ["docs/adr/0001-mkdocs.md"]),
    ],
)
def test_a_docs_path_mention_is_clean(line, expected):
    assert docs_path_mentions(line) == expected


@pytest.mark.parametrize(
    "line",
    [
        "the role's `k8s/roles/home-assistant/docs/platform.md`",
        "every `docs/*.md` page",
        "a page such as `docs/<page>.md`",
        "the `mydocs/notes.md` file",
    ],
)
def test_a_non_root_docs_path_is_flagged_as_no_mention(line):
    assert docs_path_mentions(line) == []
