"""`verify_promotion.wait_settled` reads an absent `prod` as a first run only with no `last-good`.

The seed and the example count come from `tests/hypothesis_profiles.py`.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_wait_settled_properties.py
"""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from deploy_tools import forge
from deploy_tools.artifact_retention import LAST_GOOD_TAG, PROD_TAG
from deploy_tools.promote_lib import verify_promotion as vp

DIGESTS = st.from_regex(r"sha256:[0-9a-f]{64}", fullmatch=True)


@st.composite
def tags(draw):
    """`last-good`'s digest or None, and a `prod` that reads absent or names the same digest."""
    last_good = draw(st.none() | DIGESTS)
    prod = draw(st.sampled_from([None, last_good]))
    return {PROD_TAG: prod, LAST_GOOD_TAG: last_good}


@given(tags())
def test_an_absent_prod_settles_only_where_last_good_is_absent_too(read):
    absent_beside_last_good = read[PROD_TAG] is None and read[LAST_GOOD_TAG] is not None

    def settle():
        return vp.wait_settled(
            lambda: "none",
            read.get,
            lambda tag: f"the 404 trace of {tag}",
            lambda _: None,
            lambda: 0.0,
            revert_rule=False,
        )

    if absent_beside_last_good:
        with pytest.raises(forge.ForgeError, match=f"the 404 trace of {PROD_TAG}\\)"):
            settle()
    else:
        settled = settle()
        assert (settled.prod, settled.last_good) == (
            read[PROD_TAG],
            read[LAST_GOOD_TAG],
        )
