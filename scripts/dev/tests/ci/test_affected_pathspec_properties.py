"""`affected_lib/pathspec.py:matches` agrees with `git ls-files` over generated trees and specs.

A matcher that leaves out a path git lists would leave out a module the add or delete
affects, and only the nightly sweep would notice. So the oracle is git itself: each example
loads its paths into a scratch index and asks `git ls-files` what one pathspec lists.

Run: uv run pytest scripts/dev/tests/ci/test_affected_pathspec_properties.py
"""

import pytest
from dev.affected_lib import pathspec, trace
from hypothesis import assume, given
from hypothesis import strategies as st

from lib.git_testing import git, git_out, init_repo

# Short names make the generated paths share prefixes, which is where prefix rules go wrong.
_NAMES = ("a", "b", "ab", "a.b")
_paths = st.lists(st.sampled_from(_NAMES), min_size=1, max_size=3).map("/".join)
_specs = st.lists(
    st.sampled_from(("a", "b", ".", "/", "*", "?", "**")), min_size=1, max_size=6
).map("".join)


def _as_tree(paths: set[str]) -> list[str]:
    """`paths` less each one another path sits under: one path cannot be a file and a directory."""
    return sorted(p for p in paths if not any(o.startswith(f"{p}/") for o in paths))


@pytest.fixture(scope="module")
def scratch_repo(tmp_path_factory):
    repo = init_repo(tmp_path_factory.mktemp("pathspec") / "repo")
    empty = git_out(repo, "hash-object", "-w", "/dev/null")
    return repo, empty


@given(paths=st.sets(_paths, min_size=1, max_size=8), spec=_specs)
def test_a_spec_matches_exactly_the_paths_git_lists_for_it(scratch_repo, paths, spec):
    start = trace.Start(("git", "ls-files", "--", spec), "/r")
    assume(pathspec.listed_by([start], "/r") == {spec})
    repo, empty = scratch_repo
    tree = _as_tree(paths)
    git(repo, "read-tree", "--empty")
    entries = [
        arg for path in tree for arg in ("--cacheinfo", f"100644,{empty},{path}")
    ]
    git(repo, "update-index", "--add", *entries)

    listed = set(git(repo, "ls-files", "-z", "--", spec).stdout.split("\0")) - {""}

    assert {path for path in tree if pathspec.matches(spec, path)} == listed
