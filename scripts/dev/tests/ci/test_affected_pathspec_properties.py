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


def _load(repo, empty, paths: set[str]) -> list[str]:
    tree = _as_tree(paths)
    git(repo, "read-tree", "--empty")
    entries = [
        arg for path in tree for arg in ("--cacheinfo", f"100644,{empty},{path}")
    ]
    git(repo, "update-index", "--add", *entries)
    return tree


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
    tree = _load(repo, empty, paths)

    listed = set(git(repo, "ls-files", "-z", "--", spec).stdout.split("\0")) - {""}

    assert {path for path in tree if pathspec.matches(spec, path)} == listed


_args = st.lists(
    st.one_of(
        _specs,
        _specs.map(lambda spec: f"{{repo}}/{spec}"),
        _specs.map(lambda spec: f":!{spec}"),
        st.sampled_from(("-c", "--cached")),
    ),
    max_size=4,
)


@given(
    paths=st.sets(_paths, min_size=1, max_size=8),
    where=st.sampled_from(("", "a", "a/b", "ab")),
    changes_to=st.booleans(),
    before=_args,
    after=st.none() | _args,
)
def test_a_parsed_command_lists_no_path_its_recorded_specs_miss(
    scratch_repo, paths, where, changes_to, before, after
):
    repo, empty = scratch_repo
    tree = _load(repo, empty, paths)
    started = repo / where
    started.mkdir(parents=True, exist_ok=True)
    args = [arg.format(repo=repo) for arg in before]
    if after is not None:
        args += ["--", *(arg.format(repo=repo) for arg in after)]
    head = ("git", "-C", str(started)) if changes_to else ("git",)
    argv = (*head, "ls-files", "-z", "--full-name", *args)
    launched_in = repo if changes_to else started
    proc = git(launched_in, *argv[1:], check=False)
    assume(proc.returncode == 0)
    listed = set(proc.stdout.split("\0")) - {""}

    recorded = pathspec.listed_by([trace.Start(argv, str(launched_in))], str(repo))

    assume(recorded != {pathspec.WHOLE_INDEX})
    matched = {
        path for path in tree if any(pathspec.matches(s, path) for s in recorded)
    }
    assert listed <= matched
    if not any(arg.startswith(":!") for arg in args):
        assert listed == matched
