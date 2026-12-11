"""`superseded.moved_past` reads a later run's move only from a digest other than T's.

A read that fails or finds `prod` absent keeps the verification running, whatever T's digest.
The seed and the example count come from `tests/hypothesis_profiles.py`.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_superseded_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from deploy_tools import forge
from deploy_tools.promote_lib import superseded

DIGESTS = st.from_regex(r"sha256:[0-9a-f]{64}", fullmatch=True)


@st.composite
def reads(draw):
    """T's digest, and what one read of `prod` answers: T's, another digest, absent or an error."""
    digest = draw(DIGESTS)
    answer = draw(
        st.one_of(
            st.just(digest),
            DIGESTS,
            st.none(),
            st.builds(forge.ForgeError, st.sampled_from(["HTTP 503", "no answer"])),
        )
    )
    return digest, answer


@given(reads())
def test_only_another_digest_reads_as_a_move(case):
    digest, answer = case

    def read_prod():
        if isinstance(answer, Exception):
            raise answer
        return answer

    moved = superseded.moved_past(read_prod, digest)
    if isinstance(answer, str) and answer != digest:
        assert moved == answer
    else:
        assert moved is None
