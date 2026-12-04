"""`closing_refs.stray_commit_refs` over hand-written commit messages.

Run: uv run pytest scripts/deploy_tools/tests/land/test_closing_refs.py
"""

import pytest

from deploy_tools.land_lib import closing_refs
from deploy_tools.land_lib.pr_json import CommitMessage


def _commit(body: str) -> CommitMessage:
    return {"messageHeadline": "Add a throwaway role", "messageBody": body}


@pytest.mark.parametrize(
    "body",
    [
        "Why: the PR that\ncloses #10112 removes the role.",
        "Note: this change\ncloses #5 as a side effect.",
        "- the PR that\n  closes #10112 removes the role.",
        "Follow-up: the PR that\ncloses #5 removes it.",
        "Re-run: the PR\nfixes #8 later.",
        "Re-run: the PR that\ncloses #5.",
        "Follow-up: drop the role; the change\nfixes #5.",
    ],
)
def test_a_wrapped_keyword_continuing_a_line_is_stray(body):
    assert len(closing_refs.stray_commit_refs([_commit(body)])) == 1


def test_a_wrapped_mid_sentence_keyword_in_a_commit_is_stray():
    body = "The role is a throwaway, and the PR that\ncloses #10112 removes the role.\n"
    assert closing_refs.stray_commit_refs([_commit(body)]) == [
        "Add a throwaway role: The role is a throwaway, and the PR that "
        "closes #10112 removes the role."
    ]


@pytest.mark.parametrize(
    "body",
    [
        "Closes #10112",
        "The role is a throwaway.\nCloses #10112.",
        "- Closes #1\n- Closes #2",
        "Filed for later: #10112",
        "Bump vale\n- Closes #5",
        "Co-Authored-By: A <a@b.c>\nFixes #5",
        "Signed-off-by: A <a@b.c>\nCo-Authored-By: B <b@c.d>\nCloses #5",
        "Refs: #3\nCloses #5",
        "Refs #1364\nCloses #1727",
        "Closes #2419 (the primitives half)\nCloses #2440",
    ],
)
def test_a_deliberate_close_in_a_commit_is_clean(body):
    assert closing_refs.stray_commit_refs([_commit(body)]) == []


@pytest.mark.parametrize(
    "body",
    [
        "- Add a role\nCloses #5",
        "* Add a role\nFixes #5",
        "1. Add a role\nCloses #5",
        "> A quoted line\nCloses #5",
    ],
)
def test_a_close_line_directly_under_a_list_is_clean(body):
    assert closing_refs.stray_commit_refs([_commit(body)]) == []
