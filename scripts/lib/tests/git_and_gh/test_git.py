"""The shared git runner: the repository is chosen by cwd, never by the environment."""

import subprocess

import pytest

from dev.affected_lib import pathspec
from dev.affected_lib.trace import Start
from lib import git as lib_git
from lib.git import (
    git,
    git_dirty,
    git_stdout,
    is_plain_pathspec,
    past_a_fetch_race,
    pathspec_batches,
    tracked_matching,
)
from lib.git_testing import commit, init_repo
from lib.proc_testing import fake_bin, path_with


def _repo(path, **files):
    init_repo(path)
    commit(path, "init", **{"a.txt": "a\n"}, **files)
    return path


def _fetch(*stderrs):
    """A fetch that prints each of `stderrs` in turn, failing on one that is not empty."""
    left = list(stderrs)

    def fetch():
        err = left.pop(0)
        return subprocess.CompletedProcess(["git", "fetch"], 1 if err else 0, "", err)

    return fetch, left


@pytest.mark.parametrize(
    "race",
    [
        "error: fetching ref refs/remotes/origin/master failed: incorrect old value provided",
        "error: cannot lock ref 'refs/remotes/origin/master': is at a but expected b",
    ],
)
def test_a_fetch_another_fetch_beat_is_run_again(race):
    fetch, left = _fetch(race, race, "")
    assert past_a_fetch_race(fetch).returncode == 0 and left == []


def test_a_fetch_that_failed_for_another_reason_is_final():
    fetch, left = _fetch("fatal: unable to access: Could not resolve host", "")
    assert past_a_fetch_race(fetch).returncode == 1 and left == [""]


def test_a_fetch_origin_never_answers_reads_as_a_failed_fetch(tmp_path, monkeypatch):
    bin_dir = fake_bin(tmp_path, git="exec sleep 30\n")
    monkeypatch.setenv("PATH", path_with(bin_dir))
    done = lib_git.fetch("master", cwd=tmp_path, timeout=0.2)
    assert done.returncode != 0
    assert "no answer from origin" in done.stderr


def test_an_inherited_git_dir_does_not_redirect_the_call(tmp_path, monkeypatch):
    """The hook case: GIT_DIR points elsewhere, and cwd must still win."""
    other = _repo(tmp_path / "other")
    mine = _repo(tmp_path / "mine")
    (mine / "b.txt").write_text("b\n")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    assert "b.txt" in git_stdout("status", "--porcelain", cwd=mine)


def test_check_true_raises_on_a_bad_ref(tmp_path):
    _repo(tmp_path)
    with pytest.raises(subprocess.CalledProcessError):
        git("rev-parse", "--verify", "no-such-ref", cwd=tmp_path)


def test_a_modified_tracked_file_is_flagged(tmp_path):
    _repo(tmp_path)
    (tmp_path / "a.txt").write_text("changed\n")
    assert git_dirty(tmp_path) is True
    # Still dirty with untracked excluded: the change is to a TRACKED file.
    assert git_dirty(tmp_path, include_untracked=False) is True


def test_an_untracked_file_is_flagged_only_when_untracked_files_count(tmp_path):
    """The distinction the whole helper exists for.

    One untracked file counted by a bare `--porcelain` check is what parks `homelab-checkout-sync`;
    a job that commits a known set of files wants the other answer, so that an operator's unrelated
    scratch file does not make it skip its run.
    """
    _repo(tmp_path)
    (tmp_path / "scratch.txt").write_text("scratch\n")
    assert git_dirty(tmp_path) is True
    assert git_dirty(tmp_path, include_untracked=False) is False


def test_paths_scope_the_question(tmp_path):
    _repo(tmp_path)
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.txt").write_text("b\n")
    assert git_dirty(tmp_path, paths=["sub"]) is True
    assert git_dirty(tmp_path, paths=["a.txt"]) is False


@pytest.mark.parametrize("spec", ["a/b.py", "docs/", "*.md", "*/x?.py", "...add"])
def test_a_path_or_glob_is_a_plain_pathspec(spec):
    assert is_plain_pathspec(spec)


@pytest.mark.parametrize(
    "spec",
    ["", "/a", "a//b", "a/./b", "../a", ":(top)a", ":!a", "a\\*", "[ab].py", "/"],
)
def test_magic_or_a_path_no_tracked_file_spells_is_not_a_plain_pathspec(spec):
    assert not is_plain_pathspec(spec)


def test_pathspec_batches_drop_refused_specs_and_split_past_the_argv_cap():
    specs = [f"d/{i:04}.py" for i in range(1500)]
    batches = pathspec_batches([*reversed(specs), ":(top)x", specs[0]])
    assert [b[0] for b in batches] == ["--"] * len(batches) and len(batches) > 1
    assert [s for b in batches for s in b[1:]] == specs
    assert pathspec_batches([":!a", "a/../b"]) == []


def test_tracked_matching_reads_the_index_through_a_narrow_pathspec():
    """The affected-test table must see a pathspec, not a whole-index read, or any add selects the caller."""
    repo = "/repo"
    argv = ("git", *lib_git._ls_files_args(["k8s/roles/**/*.sh.j2", "hosts/*/x.sh.j2"]))
    specs = pathspec.listed_by([Start(argv, repo)], repo)
    assert specs == {
        pathspec.Spec("k8s/roles/**.sh.j2"),
        pathspec.Spec("hosts/*/x.sh.j2"),
    }


def test_tracked_matching_leaves_out_only_files_below_a_skipped_directory(tmp_path):
    kept = ("roles/a/x.py", "roles/a/unittests/y.py", "roles/a/tests.py")
    _repo(tmp_path, **dict.fromkeys((*kept, "roles/a/tests/z.py", "tests/w.py"), "t\n"))
    found = tracked_matching(tmp_path, "**/*.py", skip_dirs=("tests",))
    assert found == sorted(tmp_path / rel for rel in kept)


def test_a_skipped_name_in_the_globs_own_directory_leaves_nothing(tmp_path):
    rel = "roles/tests/fixtures/x.py"
    _repo(tmp_path, **{rel: "t\n"})
    assert tracked_matching(tmp_path, "roles/tests/**/*.py") == [tmp_path / rel]
    assert tracked_matching(tmp_path, "roles/tests/**/*.py", skip_dirs=("tests",)) == []


def test_a_skipped_directory_reaches_the_table_as_an_exclude():
    repo = "/repo"
    argv = ("git", *lib_git._ls_files_args(["k8s/**/*.py"], ["tests"]))
    specs = pathspec.listed_by([Start(argv, repo)], repo)
    assert specs == {pathspec.Spec("k8s/**.py", ("k8s/*/tests/*", "k8s/tests/*"))}
    (spec,) = specs
    assert spec.matches("k8s/roles/a/x.py")
    assert not spec.matches("k8s/roles/vault-mcp/tests/test_x.py")
