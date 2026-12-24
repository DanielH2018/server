"""Property: only an answer `kubectl auth can-i` printed becomes a permission or a denial."""

import subprocess

import pytest
from hypothesis import given
from hypothesis import strategies as st

from diagnostics.probe_lib.readonly_rbac import rbac_answer
from lib import observability

CODES = st.integers(0, 255)
REASON = st.one_of(st.just(""), st.text().map(lambda text: f" - {text}"))


def _finished(code, stdout):
    return subprocess.CompletedProcess(["kubectl"], code, stdout, "")


@given(code=CODES, word=st.sampled_from(["yes", "no"]), reason=REASON)
def test_a_printed_answer_is_read_whatever_the_exit_code(code, word, reason):
    assert rbac_answer(_finished(code, f"{word}{reason}\n")) is (word == "yes")


@given(
    code=CODES,
    stdout=st.text().filter(lambda text: text.split()[:1] not in (["yes"], ["no"])),
)
def test_output_without_an_answer_is_unreadable(code, stdout):
    with pytest.raises(observability.Unreadable):
        rbac_answer(_finished(code, stdout))
