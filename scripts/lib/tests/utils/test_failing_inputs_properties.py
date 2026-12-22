"""Properties of the `PROBE-FAILING:` line: what `render` writes, `parse` reads back.

The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/lib/tests/utils/test_failing_inputs_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from lib.failing_inputs import PREFIX, parse, render

_other_lines = st.lists(st.text().filter(lambda t: PREFIX not in t))


@given(st.sets(st.text()), _other_lines, _other_lines)
def test_the_names_read_back_from_any_output_around_the_line(names, before, after):
    assert parse("\n".join([*before, render(names), *after])) == names


@given(st.text())
def test_output_the_probe_did_not_write_names_nothing_or_strings(text):
    """A cut or garbled line never raises inside a landing."""
    found = parse(f"{PREFIX}{text}")
    assert all(isinstance(name, str) for name in found)
