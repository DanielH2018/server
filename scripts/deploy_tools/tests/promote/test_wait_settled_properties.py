"""`verify_promotion.wait_settled` settles on `prod` and `last-good` together or on neither.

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


def _settle(digest) -> vp.Settled:
    return vp.wait_settled(
        lambda: "none",
        digest,
        lambda tag: f"the 404 trace of {tag}",
        lambda _: None,
        lambda: 0.0,
        revert_rule=False,
    )


@st.composite
def tags(draw):
    """The digests of `prod` and `last-good`: neither, either one alone, or both the same."""
    digest = draw(DIGESTS)
    present = draw(st.sets(st.sampled_from([PROD_TAG, LAST_GOOD_TAG])))
    return {
        tag: digest if tag in present else None for tag in (PROD_TAG, LAST_GOOD_TAG)
    }


@given(tags())
def test_a_tag_absent_beside_the_other_never_settles(read):
    absent = [tag for tag, digest in read.items() if digest is None]
    if len(absent) == 1:
        with pytest.raises(forge.ForgeError, match=f"the 404 trace of {absent[0]}\\)"):
            _settle(read.get)
    else:
        settled = _settle(read.get)
        assert (settled.prod, settled.last_good) == (
            read[PROD_TAG],
            read[LAST_GOOD_TAG],
        )


@given(
    DIGESTS,
    st.sampled_from([PROD_TAG, LAST_GOOD_TAG]),
    st.integers(1, 2 * vp.ABSENT_REREADS),
)
def test_a_false_404_settles_when_a_re_read_finds_the_tag(digest, tag, false_404s):
    left = [false_404s]

    def read(asked: str) -> str | None:
        if asked == tag and left[0]:
            left[0] -= 1
            return None
        return digest

    if false_404s > vp.ABSENT_REREADS:
        with pytest.raises(forge.ForgeError, match=f"the 404 trace of {tag}\\)"):
            _settle(read)
    else:
        settled = _settle(read)
        assert (settled.prod, settled.last_good) == (digest, digest)
