"""A `SecretRef` refuses every transform of the secret it carries.

`test_builder_render_tag.py` holds the accepting half: a builder that interpolates one.

Run: uv run pytest scripts/renderer/tests/builder/test_builder_secret_ref.py
"""

import copy
import operator
import pickle

import pytest

from renderer.builders.secret_ref import SecretRef, plain, unwrap, wrap

VALUE = "HOMELAB_SECRET__redis_password__END"

TRANSFORMS = {
    "string method": lambda s: s.lower(),
    "plus": lambda s: s + "-suffix",
    "comparison": lambda s: s == VALUE,
    "truth test": lambda s: "set" if s else "unset",
    "format spec": lambda s: f"{s:>40}",
    "slice": lambda s: s[:4],
    "str": lambda s: str(s),
    "percent": lambda s: "%s" % s,
    "map": lambda s: list(map(str, [s])),
    "attribute": lambda s: s._value,
    "attrgetter": operator.attrgetter("_value"),
    "getstate": lambda s: s.__getstate__(),
    "pickle": pickle.dumps,
    "deepcopy": copy.deepcopy,
}


@pytest.mark.parametrize("transform", TRANSFORMS.values(), ids=TRANSFORMS.keys())
def test_a_transform_of_a_secret_is_flagged(transform):
    with pytest.raises((TypeError, AttributeError)):
        transform(SecretRef(VALUE))


def test_the_default_pickle_state_of_a_secret_holds_no_value():
    assert object.__getstate__(SecretRef(VALUE)) is None


def test_wrap_makes_a_ref_of_each_named_string_and_unwrap_puts_it_back():
    ctx = {"redis_password": VALUE, "domain": "example.com", "port": 8080}
    wrapped = wrap(ctx, {"redis_password", "port"})
    assert isinstance(wrapped["redis_password"], SecretRef)
    assert wrapped["domain"] == "example.com" and wrapped["port"] == 8080
    assert unwrap(wrapped) == ctx


def test_plain_resolves_a_ref_at_any_depth_of_a_document():
    ref = SecretRef(VALUE)
    document = {"stringData": {"password": ref}, "env": [{"value": ref}]}
    assert plain(document) == {
        "stringData": {"password": VALUE},
        "env": [{"value": VALUE}],
    }
