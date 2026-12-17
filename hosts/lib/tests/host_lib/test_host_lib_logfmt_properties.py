"""Properties of `host_lib.parse_logfmt` over lines `host_lib.logfmt` writes.

Any mapping of logfmt keys to text reads back unchanged, whatever the values hold: spaces,
quotes, backslashes, `=` and Unicode whitespace included. The property tests run under the
profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest hosts/lib/tests/host_lib/test_host_lib_logfmt_properties.py
"""

from hypothesis import example, given
from hypothesis import strategies as st

import host_lib

_KEYS = st.from_regex(r"[\w.-]+", fullmatch=True)
_VALUES = st.one_of(
    st.text(),
    st.text(alphabet=st.sampled_from(' "=\\\t ab#')),
)
_FIELDS = st.dictionaries(_KEYS, _VALUES, max_size=6)


@given(fields=_FIELDS, always_quote=st.sets(_KEYS, max_size=3))
@example(fields={"msg": 'a "b" c\\d=e', "cause": ""}, always_quote={"cause"})
def test_parse_logfmt_reads_back_every_field_logfmt_wrote(fields, always_quote):
    always_quote = always_quote | set(list(fields)[: len(fields) // 2])
    line = host_lib.logfmt(fields, always_quote=always_quote)
    assert host_lib.parse_logfmt(line) == fields


@given(fields=_FIELDS)
def test_a_prefix_that_is_not_a_pair_is_skipped(fields):
    line = f"RESTART-RESULT: {host_lib.logfmt(fields)}"
    assert host_lib.parse_logfmt(line) == fields
