"""`lib/git.py:_ls_files_args` lists a superset of every path its globs full_match.

`tracked_matching` narrows git's listing with `full_match` and never widens it, so a path the
pathspec misses is a template no validator reads. `pathspec._matches` stands in for git's
own matcher; `scripts/dev/tests/ci/test_affected_pathspec_properties.py` holds it to git.
"""

from pathlib import PurePosixPath

from dev.affected_lib import pathspec
from hypothesis import given
from hypothesis import strategies as st

from lib import git as lib_git

_NAMES = ("a", "b", "templates", "x.j2")
_SEGMENTS = (*_NAMES, "*", "**", "*.j2")


@st.composite
def _glob_and_path(draw):
    """A glob of `_SEGMENTS`, and a path built segment by segment to full_match it."""
    glob = draw(st.lists(st.sampled_from(_SEGMENTS), min_size=1, max_size=5))
    path = []
    for at, segment in enumerate(glob, start=1):
        if segment == "**":
            # A trailing `**` matches one segment or more, an inner one zero or more.
            least = 1 if at == len(glob) else 0
            path += draw(st.lists(st.sampled_from(_NAMES), min_size=least, max_size=2))
        elif segment == "*":
            path.append(draw(st.sampled_from(_NAMES)))
        elif segment == "*.j2":
            path.append(draw(st.sampled_from(_NAMES)) + ".j2")
        else:
            path.append(segment)
    return "/".join(glob), "/".join(path)


@given(_glob_and_path())
def test_every_path_a_glob_matches_is_in_its_pathspec(pair):
    glob, path = pair
    assert PurePosixPath(path).full_match(glob)
    (spec,) = lib_git._ls_files_args([glob])[3:]
    assert pathspec._matches(spec, path), (spec, path)
