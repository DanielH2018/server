"""Properties of the `PROBE-FAILING:` line: what `render` writes, `parse` reads back.

The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/lib/tests/utils/test_failing_inputs_properties.py
"""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from lib.failing_inputs import PREFIX, parse, render

_other_lines = st.lists(st.text().filter(lambda t: PREFIX not in t))


@given(st.sets(st.text()), _other_lines, _other_lines)
def test_the_names_read_back_from_any_output_around_the_line(names, before, after):
    assert parse("\n".join([*before, render(names), *after])) == names


@pytest.mark.parametrize("text", ["", '["PVC', "1", '"PVCFull"', "[1]", '{"a": 1}'])
def test_a_cut_or_wrong_shaped_line_names_nothing(text):
    assert parse(f"{PREFIX} {text}") == frozenset()
