"""`lib/git.py:tracked_matching` lists what its globs match, less every path below a skipped directory.

git matches an exclude with the globs' shared directory cut off its front, which
`pathspec._matches` does not model. So each example loads its paths into a real index, and the
oracle is `full_match` over those paths.
"""

from pathlib import PurePosixPath

import pytest
from hypothesis import given
from hypothesis import strategies as st

from lib.git import tracked_matching
from lib.git_testing import git, git_out, init_repo

_DIRS = ("a", "b", "tests")
_paths = st.tuples(
    st.lists(st.sampled_from(_DIRS), max_size=4), st.sampled_from(("x.py", "y.j2"))
).map(lambda t: "/".join((*t[0], t[1])))
_globs = st.tuples(
    st.lists(st.sampled_from(_DIRS), max_size=2),
    st.lists(st.sampled_from(("a", "tests", "*", "**")), max_size=2),
    st.sampled_from(("*.py", "*", "x.py")),
).map(lambda t: "/".join((*t[0], *t[1], t[2])))


@pytest.fixture(scope="module")
def scratch_repo(tmp_path_factory):
    repo = init_repo(tmp_path_factory.mktemp("tracked") / "repo")
    return repo, git_out(repo, "hash-object", "-w", "-t", "blob", "/dev/null")


@given(
    paths=st.sets(_paths, min_size=1, max_size=8),
    globs=st.lists(_globs, min_size=1, max_size=3),
    skip_dirs=st.sets(st.sampled_from(_DIRS), max_size=2),
)
def test_the_files_found_are_the_matches_outside_every_skipped_directory(
    scratch_repo, paths, globs, skip_dirs
):
    repo, blob = scratch_repo
    git(repo, "read-tree", "--empty")
    entries = [arg for p in paths for arg in ("--cacheinfo", f"100644,{blob},{p}")]
    git(repo, "update-index", "--add", *entries)

    found = tracked_matching(repo, *globs, skip_dirs=skip_dirs)

    assert found == sorted(
        repo / path
        for path in map(PurePosixPath, paths)
        if any(path.full_match(glob) for glob in globs)
        and skip_dirs.isdisjoint(path.parts[:-1])
    )
