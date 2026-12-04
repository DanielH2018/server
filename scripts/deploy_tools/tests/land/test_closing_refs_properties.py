"""Properties of `closing_refs.stray_commit_refs` over generated, hard-wrapped commit bodies.

A commit body is wrapped at whatever width its author chose, so the wrap can put a
mid-sentence keyword at the start of a line. The verdict must not depend on the width, and a
`Closes #N` line under a list item or a trailer stays deliberate. The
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
# The wrapped tail of a sentence, which no deliberate close line is.
_LOWER_KEYWORD = st.sampled_from(["closes", "fixes", "fixed", "resolves", "close:"])
# A deliberate close line opens capitalised.
_CLOSE_LINE = st.sampled_from(["Closes", "Fixes", "Fixed", "Resolves", "Close:"])
_ISSUE = st.integers(min_value=1, max_value=99999)
_WIDTH = st.integers(min_value=10, max_value=100)
# A paragraph may open with a prose label, hyphenated or not, which is not a trailer.
_LABELLED = st.tuples(
    st.sampled_from(["", "Why: ", "Note: ", "Follow-up: ", "Re-run: "]), _WORDS
).map("".join)


def _commit(body: str) -> list[CommitMessage]:
    return [{"messageHeadline": "Change a role", "messageBody": body}]


@given(_LABELLED, _KEYWORD, _ISSUE, _WORDS, _WIDTH)
def test_a_mid_sentence_keyword_is_stray_at_any_wrap(
    before, keyword, issue, after, width
):
    body = textwrap.fill(f"{before} {keyword} #{issue} {after}.", width=width)
    assert len(closing_refs.stray_commit_refs(_commit(body))) == 1


@given(_LABELLED, _LOWER_KEYWORD, _ISSUE, _WIDTH)
def test_a_sentence_ending_on_its_keyword_is_stray_at_any_wrap(
    before, keyword, issue, width
):
    body = textwrap.fill(f"{before} {keyword} #{issue}.", width=width)
    assert len(closing_refs.stray_commit_refs(_commit(body))) == 1


@given(_WORDS, _KEYWORD, _ISSUE, _WIDTH)
def test_a_keyword_opening_its_own_sentence_is_clean_at_any_wrap(
    sentence, keyword, issue, width
):
    body = textwrap.fill(f"{sentence}. {keyword} #{issue}.", width=width)
    assert closing_refs.stray_commit_refs(_commit(body)) == []


_MARKER = st.sampled_from(["- ", "* ", "+ ", "1. ", "2) ", "> "])
_TRAILER = st.one_of(
    _ISSUE.map(lambda n: f"Refs #{n}"),
    st.tuples(_ISSUE, _ISSUE).map(lambda ns: f"Refs: #{ns[0]}, #{ns[1]}"),
    _WORDS.map(lambda w: f"Co-Authored-By: {w}"),
    st.tuples(_ISSUE, _WORDS).map(lambda t: f"Closes #{t[0]} ({t[1]})"),
)


def _item(marker: str, text: str, width: int) -> str:
    return textwrap.fill(
        f"{marker}{text}",
        width=width,
        subsequent_indent=" " * len(marker),
        break_long_words=False,
    )


@given(_MARKER, _WORDS, _WIDTH, _KEYWORD, _ISSUE)
def test_a_close_line_under_a_list_item_is_clean_at_any_wrap(
    marker, text, width, keyword, issue
):
    body = f"{_item(marker, text, width)}\n{keyword} #{issue}"
    assert closing_refs.stray_commit_refs(_commit(body)) == []


@given(_TRAILER, _CLOSE_LINE, _ISSUE)
def test_a_close_line_under_a_trailer_is_clean(trailer, keyword, issue):
    body = f"{trailer}\n{keyword} #{issue}"
    assert closing_refs.stray_commit_refs(_commit(body)) == []


@given(_MARKER, _WORDS, _KEYWORD, _ISSUE, _WORDS, _WIDTH)
def test_a_mid_sentence_keyword_in_a_list_item_is_stray_at_any_wrap(
    marker, before, keyword, issue, after, width
):
    body = _item(marker, f"{before} {keyword} #{issue} {after}.", width)
    assert len(closing_refs.stray_commit_refs(_commit(body))) == 1
