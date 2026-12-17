"""`closing_refs.stray_commit_refs` over hand-written commit messages.

Run: uv run pytest scripts/deploy_tools/tests/land/test_closing_refs.py
"""

import pytest

from deploy_tools.land_lib import closing_refs
from deploy_tools.land_lib.pr_json import CommitMessage


def _commit(body: str) -> CommitMessage:
    return {"messageHeadline": "Add a throwaway role", "messageBody": body}


def test_a_wrapped_keyword_after_a_semicolon_is_stray():
    body = "Follow-up: drop the role; the change\nfixes #5."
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
        "- Closes #1\n- Closes #2",
        "Filed for later: #10112",
        "Bump vale\n- Closes #5",
        "Signed-off-by: A <a@b.c>\nCo-Authored-By: B <b@c.d>\nCloses #5",
    ],
)
def test_a_deliberate_close_in_a_commit_is_clean(body):
    assert closing_refs.stray_commit_refs([_commit(body)]) == []
