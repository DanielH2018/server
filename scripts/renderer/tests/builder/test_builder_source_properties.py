"""A builder's files are refused for a shared name exactly when two files define it.

The oracle is the construction: each file is generated from the names it defines, with
repeats inside one file allowed. The property tests run under the profile
`tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/renderer/tests/builder/test_builder_source_properties.py
"""

import ast
import keyword

import pytest
from hypothesis import given
from hypothesis import strategies as st

from renderer.builders.source import ENTRIES, refusals

_names = st.from_regex(r"[a-z][a-z_]{0,6}", fullmatch=True).filter(
    lambda name: not keyword.iskeyword(name) and name not in ENTRIES
)


def _source(names: list[str]) -> ast.Module:
    return ast.parse("".join(f"def {name}(ctx):\n    return {{}}\n" for name in names))


@given(files=st.lists(st.lists(_names, max_size=4), min_size=1, max_size=3))
def test_a_name_is_refused_only_when_two_files_define_it(files):
    sources = {
        "builder.py" if i == 0 else f"builder_lib/part{i}.py": _source(names)
        for i, names in enumerate(files)
    }
    shared = [
        name
        for i, names in enumerate(files)
        for name in set(names)
        if any(name in other for j, other in enumerate(files) if j < i)
    ]
    if shared:
        with pytest.raises(ValueError, match="both define"):
            refusals(sources, set(), "manifests")
    else:
        assert refusals(sources, set(), "manifests") == []
