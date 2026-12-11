"""A script counts as imported only through an absolute import, never a relative one.

A role builder's parts import each other relatively, and a part's name such as `metrics`
can match a script under `scripts/`. The property tests run under the profile
`tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/lib/tests/script_census/test_script_classify_properties.py
"""

import keyword

from hypothesis import given
from hypothesis import strategies as st

from lib.script_classify import _imported_names

_identifiers = st.from_regex(r"[a-z][a-z_]{0,8}", fullmatch=True).filter(
    lambda name: not keyword.iskeyword(name)
)


@given(
    path=st.lists(_identifiers, min_size=1, max_size=3),
    names=st.lists(_identifiers, min_size=1, max_size=3),
    level=st.integers(min_value=1, max_value=3),
)
def test_a_relative_import_names_no_module(path, names, level):
    source = f"from {'.' * level}{'.'.join(path)} import {', '.join(names)}\n"
    assert _imported_names(source) == set()


@given(
    path=st.lists(_identifiers, min_size=1, max_size=3),
    names=st.lists(_identifiers, min_size=1, max_size=3),
)
def test_an_absolute_import_names_its_module_and_each_name(path, names):
    source = f"from {'.'.join(path)} import {', '.join(names)}\n"
    assert _imported_names(source) == {path[-1], *names}
