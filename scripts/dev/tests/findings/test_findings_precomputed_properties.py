"""`precomputed._imports` over generated `from <package> import <names>` lines.

Run: uv run pytest scripts/dev/tests/findings/test_findings_precomputed_properties.py
"""

from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st

from dev.findings_lib.precomputed import _imports

MODULE = Path("s/pkg_lib/mod.py")
# Names that are not the module, two of which contain its stem.
_OTHERS = st.lists(st.sampled_from(["other", "mod_x", "a_mod", "Zed"]), max_size=3)


def _line(package: str, names: list[str], wrapped: bool) -> str:
    if wrapped:
        inner = "".join(f"    {n},\n" for n in names)
        return f"import os\nfrom {package} import (\n{inner})\n"
    return f"import os\nfrom {package} import {', '.join(names)}\n"


@given(
    prefix=st.sampled_from(["", "dev.", "a.b."]),
    package=st.sampled_from(["pkg_lib", "other_lib", "pkg_lib_x", "x_pkg_lib"]),
    before=_OTHERS,
    after=_OTHERS,
    named=st.booleans(),
    wrapped=st.booleans(),
)
def test_a_from_import_matches_only_the_module_from_its_own_package(
    prefix, package, before, after, named, wrapped
):
    names = [*before, *(["mod"] if named else []), *after] or ["other"]
    text = _line(prefix + package, names, wrapped)
    matched = _imports(MODULE).search(text) is not None
    assert matched == (named and package == "pkg_lib")
