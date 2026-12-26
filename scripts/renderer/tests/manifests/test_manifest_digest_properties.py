"""Properties of the digests a Job's name embeds: of its spec, and of the ConfigMap it mounts.

A Job's pod template is immutable, so a change the digest misses keeps the name and never
runs. The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/renderer/tests/manifests/test_manifest_digest_properties.py
"""

import string

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from renderer.builders.secret_ref import SecretRef
from renderer.renderer_lib.digest8 import configmap_digest8, digest8, job_spec_digest8

_WORD = st.text(string.ascii_lowercase + string.digits, min_size=1, max_size=8)
_SCALAR = st.one_of(
    _WORD,
    st.integers(-5, 5),
    st.booleans(),
    st.none(),
    st.text(string.ascii_letters + " :#-'\"", max_size=12),
)
_VALUE = st.recursive(
    _SCALAR,
    lambda inner: st.one_of(
        st.lists(inner, min_size=1, max_size=3),
        st.dictionaries(_WORD, inner, min_size=1, max_size=3),
    ),
    max_leaves=12,
)
_MAPPING = st.dictionaries(_WORD, _VALUE, max_size=4)
_JOB_SPECS = st.fixed_dictionaries(
    {
        "backoffLimit": st.integers(0, 3),
        "activeDeadlineSeconds": st.integers(1, 600),
        "template": _MAPPING,
    }
)
_TEXTS = st.dictionaries(_WORD, st.text(max_size=12), max_size=3)
_CONFIGMAPS = st.fixed_dictionaries({"data": _TEXTS, "binaryData": _TEXTS})


@pytest.mark.parametrize(
    ("digest", "objects"),
    [
        (lambda spec: job_spec_digest8({"spec": spec}), _JOB_SPECS),
        (configmap_digest8, _CONFIGMAPS),
    ],
    ids=["job-spec", "configmap"],
)
@given(data=st.data())
def test_a_change_to_any_field_moves_the_digest_and_key_order_does_not(
    digest, objects, data
):
    before = data.draw(objects)
    field = data.draw(st.sampled_from(sorted(before)))
    after = before | {field: data.draw(objects)[field]}
    assume(after != before)
    assert digest(after) != digest(before)
    assert digest(dict(reversed(before.items()))) == digest(before)


def _around(inner: st.SearchStrategy) -> st.SearchStrategy:
    """A list or a mapping that holds a value of `inner` among generated values."""
    in_a_list = st.tuples(
        st.lists(_VALUE, max_size=2), inner, st.lists(_VALUE, max_size=2)
    ).map(lambda t: [*t[0], t[1], *t[2]])
    in_a_mapping = st.tuples(
        st.dictionaries(_WORD, _VALUE, max_size=2), _WORD, inner
    ).map(lambda t: {**t[0], t[1]: t[2]})
    return st.one_of(in_a_list, in_a_mapping)


_HOLDING_A_REF = st.recursive(_WORD.map(SecretRef), _around, max_leaves=6)


@given(_HOLDING_A_REF)
def test_a_secret_anywhere_in_the_objects_is_never_digested(value):
    with pytest.raises(TypeError):
        digest8(value)
