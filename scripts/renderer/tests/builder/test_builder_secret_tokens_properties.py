"""The tokens and the substitution that `run_builder` builds its check on.

Each key gets one token of its set's shape, the two sets share no character and differ in
length, and the swap puts a value in place of each whole token and nowhere else, whatever
text and whatever other tokens sit beside it. A token that a builder transformed is no
token, so two builds that transformed one differ.

The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/renderer/tests/builder/test_builder_secret_tokens_properties.py
"""

import string

import pytest
from hypothesis import given
from hypothesis import strategies as st

from renderer.builders.secret_tokens import (
    TOKENS_A,
    TOKENS_B,
    TokenSet,
    first_difference,
    replaced,
)

KINDS = [TOKENS_A, TOKENS_B]
KEYS = st.lists(
    st.text(alphabet=string.ascii_lowercase + "_", min_size=1, max_size=12),
    min_size=1,
    max_size=6,
    unique=True,
)
TRANSFORMS = {
    "reversed": lambda text: text[::-1],
    "upper-cased": lambda text: text.upper(),
    "sliced": lambda text: text[:5],
    "measured": lambda text: str(len(text)),
}


def _alphabet(kind: TokenSet) -> str:
    return kind.mark + kind.body + "-_ ${}"


@given(keys=KEYS)
def test_each_key_has_one_token_of_its_sets_shape_and_no_character_in_common(keys):
    found = {kind.name: kind.tokens(keys) for kind in KINDS}

    for kind in KINDS:
        tokens = found[kind.name]
        assert tokens == kind.tokens(keys)
        assert len(set(tokens.values())) == len(keys)
        for token in tokens.values():
            assert len(token) == kind.length
            assert token[0] == kind.mark and kind.mark not in token[1:]
            assert set(token[1:]) <= set(kind.body)
    letters, mixed = found["a"].values(), found["b"].values()
    assert all(token.islower() for token in letters)
    assert all(token[0].isdigit() for token in mixed)
    assert not set("".join(letters)) & set("".join(mixed))
    assert TOKENS_A.length != TOKENS_B.length


@pytest.mark.parametrize("kind", KINDS, ids=[kind.name for kind in KINDS])
@given(keys=KEYS, data=st.data())
def test_a_swap_replaces_each_whole_token_and_leaves_every_other_character(
    kind, keys, data
):
    tokens = kind.tokens(keys)
    fills = {key: data.draw(st.text(max_size=12)) for key in keys}
    # A literal shorter than a token holds none, and its marks can start no token beside one.
    literal = st.text(alphabet=_alphabet(kind), max_size=kind.length - 1)
    parts = data.draw(st.lists(st.tuples(literal, st.sampled_from(keys)), max_size=6))
    tail = data.draw(literal)
    text = "".join(lit + tokens[key] for lit, key in parts) + tail
    wanted = "".join(lit + fills[key] for lit, key in parts) + tail

    assert kind.swapper(tokens, fills)(text) == wanted


@pytest.mark.parametrize("name", TRANSFORMS)
@given(keys=KEYS, tail=st.text(alphabet=string.ascii_lowercase, max_size=8))
def test_a_token_a_builder_transformed_makes_the_two_builds_differ(name, keys, tail):
    fills = {key: f"value-of-{key}" for key in keys}
    ships = []
    for kind in KINDS:
        tokens = kind.tokens(keys)
        ships.append(
            (
                {"f.yaml": [{"v": TRANSFORMS[name](tokens[keys[0]] + tail)}]},
                kind.swapper(tokens, fills),
                kind.swapper(tokens, {key: "${" + key + "}" for key in keys}),
            )
        )
    (a, swap_a, show), (b, swap_b, _) = ships

    assert first_difference(a, b, swap_a, swap_b, show) == "f.yaml[0].v"


@given(keys=KEYS, tail=st.text(alphabet=string.ascii_lowercase, max_size=8))
def test_a_token_written_whole_makes_the_two_builds_agree(keys, tail):
    fills = {key: f"value-of-{key}" for key in keys}
    ships = []
    for kind in KINDS:
        tokens = kind.tokens(keys)
        document = {"f.yaml": [{tokens[key]: f"{tokens[key]}{tail}" for key in keys}]}
        ships.append((document, kind.swapper(tokens, fills)))
    (a, swap_a), (b, swap_b) = ships

    assert first_difference(a, b, swap_a, swap_b, swap_a) is None
    assert replaced(a, swap_a) == replaced(b, swap_b)
