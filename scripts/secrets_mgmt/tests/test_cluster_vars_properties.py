"""`value_refusals` over generated values of a key that Flux substitutes inside longer text.

The oracle is the YAML reader Flux's build reads the substituted resource with: a value
`value_refusals` accepts parses back whole from each plain-scalar shape, with the placeholder
after text or first, neither cut short by a comment nor read as another kind of node. The property tests run under the
profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/secrets_mgmt/tests/test_cluster_vars_properties.py
"""

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from _cluster_vars_fixture import EXPECTED, VALUES
from lib import yaml_fast
from secrets_mgmt.cluster_vars import value_refusals

VALUE = st.text(alphabet=st.sampled_from(list("ab #:'@/%&*!|>{}[],?-`")), min_size=1)


@pytest.mark.parametrize(
    "shape",
    ["requirepass {}", "redis://:{}@redis:6379/0", "password={} x", "{}@host", "{} x"],
)
@given(value=VALUE)
def test_an_accepted_value_survives_substitution_into_a_plain_scalar(shape, value):
    assume(value_refusals({**VALUES, "alpha_one": value}, EXPECTED) == [])
    text = shape.format(value)
    assert yaml_fast.safe_load(f"v: {text}\n") == {"v": text}
