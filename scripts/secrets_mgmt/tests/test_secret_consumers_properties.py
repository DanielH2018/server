"""`consumers.references` over key names that are a prefix, suffix or infix of a longer key.

The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/secrets_mgmt/tests/test_secret_consumers_properties.py
"""

from hypothesis import assume, given
from hypothesis import strategies as st

from secrets_mgmt.consumers import references

KEY_NAMES = st.from_regex(r"[a-z][a-z0-9_]{0,15}", fullmatch=True)
IDENTIFIER_RUNS = st.from_regex(r"[A-Za-z0-9_]{1,8}", fullmatch=True)
BOUNDARIES = st.sampled_from(
    ["", " ", "{{ ", " }}", ".", ":", '"', "'", "-", "$", "\n", "|", "("]
)
SURROUNDINGS = st.text(alphabet=" {}.:\"'-$\n|()=", max_size=6)


@given(
    name=KEY_NAMES,
    before=st.one_of(st.just(""), IDENTIFIER_RUNS),
    after=st.one_of(st.just(""), IDENTIFIER_RUNS),
    left=SURROUNDINGS,
    right=SURROUNDINGS,
)
def test_a_longer_key_that_contains_the_name_does_not_reference_it(
    name, before, after, left, right
):
    assume(before or after)
    assert not references(name, left + before + name + after + right)


@given(
    name=KEY_NAMES,
    start=BOUNDARIES,
    end=BOUNDARIES,
    left=SURROUNDINGS,
    right=SURROUNDINGS,
)
def test_the_name_between_non_identifier_characters_references_it(
    name, start, end, left, right
):
    assert references(name, left + start + name + end + right)
