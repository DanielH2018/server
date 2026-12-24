"""`affected_lib/pathspec.py:Spec.matches` agrees with git over generated trees and specs.

A matcher that leaves out a path git lists would leave out a module the add or delete
affects, and only the nightly sweep would notice. So the oracle is git itself: each example
loads its paths into a scratch index and asks git what one pathspec lists, or what one command
reads at a tree written from that index.

Run: uv run pytest scripts/dev/tests/ci/test_affected_pathspec_properties.py
"""

import tarfile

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


def _load(repo, blob, paths: set[str]) -> list[str]:
    tree = _as_tree(paths)
    git(repo, "read-tree", "--empty")
    entries = [arg for path in tree for arg in ("--cacheinfo", f"100644,{blob},{path}")]
    git(repo, "update-index", "--add", *entries)
    return tree


@pytest.fixture(scope="module")
def scratch_repo(tmp_path_factory):
    scratch = tmp_path_factory.mktemp("pathspec")
    repo = init_repo(scratch / "repo")
    line = scratch / "line"
    line.write_text("x\n")
    return repo, git_out(repo, "hash-object", "-w", str(line))


@pytest.fixture(scope="module")
def empty_tree(scratch_repo):
    return git_out(scratch_repo[0], "hash-object", "-t", "tree", "/dev/null")


@given(paths=st.sets(_paths, min_size=1, max_size=8), spec=_specs)
def test_a_spec_matches_exactly_the_paths_git_lists_for_it(scratch_repo, paths, spec):
    start = trace.Start(("git", "ls-files", "--", spec), "/r")
    assume(pathspec.listed_by([start], "/r") == {pathspec.Spec(spec)})
    repo, blob = scratch_repo
    tree = _load(repo, blob, paths)

    listed = set(git(repo, "ls-files", "-z", "--", spec).stdout.split("\0")) - {""}

    assert {path for path in tree if pathspec.Spec(spec).matches(path)} == listed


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
    subcommand=st.sampled_from(("ls-files", "grep", "diff")),
    before=_args,
    after=st.none() | _args,
)
def test_a_parsed_command_lists_exactly_the_paths_its_recorded_specs_match(
    scratch_repo, empty_tree, paths, where, changes_to, subcommand, before, after
):
    repo, blob = scratch_repo
    tree = _load(repo, blob, paths)
    started = repo / where
    started.mkdir(parents=True, exist_ok=True)
    # An argument before `--` may be a revision, which the parse never reads as a spec.
    args = [arg.format(repo=repo) for arg in before] if subcommand == "ls-files" else []
    if after is not None:
        args += ["--", *(arg.format(repo=repo) for arg in after)]
    head = ("git", "-C", str(started)) if changes_to else ("git",)
    command = {
        "ls-files": ("ls-files", "-z", "--full-name"),
        "grep": ("grep", "--cached", "-l", "-e", "x", "-z", "--full-name"),
        "diff": ("diff", "--cached", "--name-only", "-z", empty_tree),
    }[subcommand]
    argv = (*head, *command, *args)
    launched_in = repo if changes_to else started
    proc = git(launched_in, *argv[1:], check=False)
    # `git grep` exits 1 when it lists nothing.
    assume(proc.returncode == 0 or (subcommand == "grep" and proc.returncode == 1))
    listed = set(proc.stdout.split("\0")) - {""}

    recorded = pathspec.listed_by([trace.Start(argv, str(launched_in))], str(repo))

    assume(recorded != {pathspec.WHOLE_INDEX})
    matched = {path for path in tree if any(s.matches(path) for s in recorded)}
    assert listed == matched


_revision_specs = st.lists(
    st.one_of(
        _specs,
        _specs.map(lambda spec: f":(glob){spec}"),
        _specs.map(lambda spec: f":!{spec}"),
    ),
    max_size=3,
)


def _read_by(repo, launched_in, subcommand, tree_id, specs) -> set[str]:
    """The paths `git <subcommand>` reads at `tree_id`, from the root; a refusal drops the example."""
    command = {
        "grep": ("grep", "-l", "-z", "--full-name", "-e", "x", tree_id, "--"),
        "ls-tree": ("ls-tree", "-r", "-z", "--name-only", "--full-name", tree_id, "--"),
        "archive": ("archive", "--format=tar", "-o", f"{repo}.tar", tree_id, "--"),
    }[subcommand]
    proc = git(launched_in, *command, *specs, check=False)
    # `git grep` exits 1 when it lists nothing.
    assume(proc.returncode == 0 or (subcommand == "grep" and proc.returncode == 1))
    if subcommand == "archive":
        with tarfile.open(f"{repo}.tar") as tar:
            below = launched_in.relative_to(repo)
            return {str(below / m.name) for m in tar.getmembers() if m.isfile()}
    paths = proc.stdout.split("\0")
    return {path.removeprefix(f"{tree_id}:") for path in paths} - {""}


@given(
    paths=st.sets(_paths, min_size=1, max_size=8),
    where=st.sampled_from(("", "a", "a/b")),
    subcommand=st.sampled_from(("grep", "ls-tree", "archive")),
    specs=_revision_specs,
)
def test_a_command_reads_no_path_at_a_revision_that_its_recorded_specs_miss(
    scratch_repo, paths, where, subcommand, specs
):
    repo, blob = scratch_repo
    _load(repo, blob, paths)
    tree_id = git_out(repo, "write-tree")
    launched_in = repo / where
    launched_in.mkdir(parents=True, exist_ok=True)
    read = _read_by(repo, launched_in, subcommand, tree_id, specs)

    argv = ("git", subcommand, tree_id, "--", *specs)
    recorded = pathspec.read_at_revision(
        [trace.Start(argv, str(launched_in))], str(repo)
    )

    assert {
        path for path in read if not any(s.matches(path) for s in recorded)
    } == set()


@given(
    options=st.lists(
        st.sampled_from(
            (("--no-pager",), ("--no-optional-locks",), ("-c", "a.b=c"), ("-C", "/r/a"))
        ),
        max_size=4,
    ),
    command=st.sampled_from(
        (
            ("status", "--porcelain"),
            ("worktree", "list"),
            ("show", "HEAD:a/b"),
            ("cat-file", "--batch"),
        )
    ),
)
def test_options_before_a_subcommand_do_not_change_what_it_read(options, command):
    """None of these commands takes a path from the directory `-C` names."""
    leading = [arg for option in options for arg in option]

    def read(*argv: str) -> frozenset[pathspec.Spec]:
        return pathspec.read_at_revision([trace.Start(("git", *argv), "/r")], "/r")

    assert read(*leading, *command) == read(*command)
