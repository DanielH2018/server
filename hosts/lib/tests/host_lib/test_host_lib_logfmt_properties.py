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


@given(fields=_FIELDS)
@example(fields={"msg": 'a "b" c\\d=e', "cause": ""})
def test_parse_logfmt_reads_back_every_field_logfmt_wrote(fields):
    line = host_lib.logfmt(fields)
    assert host_lib.parse_logfmt(line) == fields
    assert host_lib.parse_logfmt(f"RESTART-RESULT: {line}") == fields
