"""Properties of `closing_refs.stray_commit_refs` over generated, hard-wrapped commit bodies.

A commit body is wrapped at whatever width its author chose, so the wrap can put a
mid-sentence keyword at the start of a line. The verdict must not depend on the width. The
settings come from `tests/hypothesis_profiles.py`.

Run: uv run pytest scripts/deploy_tools/tests/land/test_closing_refs_properties.py
"""

import textwrap

from hypothesis import given
from hypothesis import strategies as st

from deploy_tools.land_lib import closing_refs
from deploy_tools.land_lib.pr_json import CommitMessage

# Letters that spell no closing keyword, so only the keyword under test can match.
_WORD = st.text(alphabet="abeghmnptu", min_size=1, max_size=8)
_WORDS = st.lists(_WORD, min_size=1, max_size=12).map(" ".join)
_KEYWORD = st.sampled_from(["closes", "Closes", "fixes", "fixed", "resolves", "close:"])
_ISSUE = st.integers(min_value=1, max_value=99999)
_WIDTH = st.integers(min_value=10, max_value=100)
# A paragraph may open with a prose label, which is not a trailer.
_LABELLED = st.tuples(st.sampled_from(["", "Why: ", "Note: "]), _WORDS).map("".join)


def _commit(body: str) -> list[CommitMessage]:
    return [{"messageHeadline": "Change a role", "messageBody": body}]


@given(_LABELLED, _KEYWORD, _ISSUE, _WORDS, _WIDTH)
def test_a_mid_sentence_keyword_is_stray_at_any_wrap(
    before, keyword, issue, after, width
):
    body = textwrap.fill(f"{before} {keyword} #{issue} {after}.", width=width)
    assert len(closing_refs.stray_commit_refs(_commit(body))) == 1


@given(_WORDS, _KEYWORD, _ISSUE, _WIDTH)
def test_a_keyword_opening_its_own_sentence_is_clean_at_any_wrap(
    sentence, keyword, issue, width
):
    body = textwrap.fill(f"{sentence}. {keyword} #{issue}.", width=width)
    assert closing_refs.stray_commit_refs(_commit(body)) == []
