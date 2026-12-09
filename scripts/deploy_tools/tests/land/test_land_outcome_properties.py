"""Properties of `next_action`, the reader that turns a landing's end into its `NEXT` row.

`next_action` is total: it never raises for any verdict, cause and exit code, because
`result_line` calls it just above the `VERDICT:` line. It returns None only for a landing that
named no verdict. A cause the table does not name decides nothing, so it reads as no cause.
A `VerdictFile` reads back the cause it was written with, whatever the detail holds, and the
line too, with any character UTF-8 cannot hold read back as its `\\uXXXX` escape.
The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_outcome_properties.py
"""

from hypothesis import example, given
from hypothesis import strategies as st

from deploy_tools.land_lib.outcome import (
    NEXT,
    Cause,
    Next,
    Outcome,
    Verdict,
    VerdictFile,
    next_action,
)

_TABLE_CAUSES = frozenset(c for _, c in NEXT if isinstance(c, str))
_causes = st.one_of(st.sampled_from(list(Cause)), st.text())
_rcs = st.integers(min_value=-(2**31), max_value=2**31)


@given(st.one_of(st.none(), st.sampled_from(list(Verdict))), _causes, _rcs)
def test_next_action_names_a_row_exactly_when_the_landing_named_a_verdict(
    verdict, cause, rc
):
    action = next_action(verdict, cause, rc)
    assert (action is None) == (verdict is None)
    assert action is None or isinstance(action, Next)


@given(
    st.sampled_from(list(Verdict)),
    st.text().filter(lambda c: c not in _TABLE_CAUSES),
    _rcs,
)
def test_a_cause_the_table_does_not_name_reads_as_no_cause(verdict, cause, rc):
    assert next_action(verdict, cause, rc) == next_action(verdict, "", rc)


@given(
    st.sampled_from(list(Verdict)),
    # `read_text` reads a `\r` as a newline, so a detail holding one reads back changed.
    st.text(st.characters(exclude_characters="\r")),
    st.one_of(st.just(""), st.sampled_from(list(Cause))),
    st.sampled_from([1, 75]),
)
@example(verdict=Verdict.REFUSED, detail="\ud800", cause="", rc=1)
def test_a_verdict_file_reads_back_the_line_and_cause_it_was_written_with(
    tmp_path_factory, verdict, detail, cause, rc
):
    """A detail of any text, a newline, a `cause=` line or a lone surrogate included, never shifts the cause."""
    path = tmp_path_factory.mktemp("verdict") / "7.verdict"
    line = Outcome(rc, detail, verdict).file_line()
    VerdictFile(line, cause).write(str(path))
    utf8_line = line.encode("utf-8", "backslashreplace").decode("utf-8")
    assert VerdictFile.parse(path.read_text(encoding="utf-8")) == VerdictFile(
        utf8_line, cause
    )
