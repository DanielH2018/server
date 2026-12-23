"""The shared git runner: the repository is chosen by cwd, never by the environment."""

import subprocess

import pytest

from dev.affected_lib import pathspec
from dev.affected_lib.trace import Start
from lib import git as lib_git
from lib.git import (
    git,
    git_dirty,
    git_env,
    git_stdout,
    is_plain_pathspec,
    pathspec_batches,
    tracked_matching,
)
from lib.proc_testing import run


def test_the_shared_environment_drops_an_inherited_git_dir(monkeypatch):
    """`git()` and `git_process()` both start git under this, so neither can be redirected."""
    monkeypatch.setenv("GIT_DIR", "/elsewhere/.git")
    monkeypatch.setenv("GIT_WORK_TREE", "/elsewhere")
    monkeypatch.setenv("NOT_GIT_DIR", "kept")
    env = git_env()
    assert "GIT_DIR" not in env and "GIT_WORK_TREE" not in env
    assert env["NOT_GIT_DIR"] == "kept"


def _init_repo(path):
    env = {"GIT_CONFIG_GLOBAL": "/dev/null", "HOME": str(path), "PATH": "/usr/bin:/bin"}
    run(["git", "init", "-q", "-b", "master", str(path)], check=True, env=env)
    (path / "a.txt").write_text("a\n")
    run(["git", "add", "a.txt"], cwd=path, check=True, env=env)
    run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "commit",
            "-q",
            "-m",
            "init",
            "--no-gpg-sign",
        ],
        cwd=path,
        check=True,
        env=env,
    )


def test_git_stdout_reads_the_repo_at_cwd(tmp_path):
    _init_repo(tmp_path)
    assert git_stdout("rev-parse", "--abbrev-ref", "HEAD", cwd=tmp_path) == "master"


def test_an_inherited_git_dir_does_not_redirect_the_call(tmp_path, monkeypatch):
    """The hook case: GIT_DIR points elsewhere, and cwd must still win."""
    other = tmp_path / "other"
    other.mkdir()
    _init_repo(other)
    mine = tmp_path / "mine"
    mine.mkdir()
    _init_repo(mine)
    (mine / "b.txt").write_text("b\n")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    assert "b.txt" in git_stdout("status", "--porcelain", cwd=mine)


def test_check_true_raises_on_a_bad_ref(tmp_path):
    _init_repo(tmp_path)
    with pytest.raises(subprocess.CalledProcessError):
        git("rev-parse", "--verify", "no-such-ref", cwd=tmp_path)


def test_check_false_returns_the_exit_code(tmp_path):
    _init_repo(tmp_path)
    done = git("rev-parse", "--verify", "no-such-ref", cwd=tmp_path, check=False)
    assert done.returncode != 0


def test_a_clean_tree_is_clean(tmp_path):
    _init_repo(tmp_path)
    assert git_dirty(tmp_path) is False


def test_a_modified_tracked_file_is_flagged(tmp_path):
    _init_repo(tmp_path)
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
    _init_repo(tmp_path)
    (tmp_path / "scratch.txt").write_text("scratch\n")
    assert git_dirty(tmp_path) is True
    assert git_dirty(tmp_path, include_untracked=False) is False


def test_paths_scope_the_question(tmp_path):
    _init_repo(tmp_path)
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.txt").write_text("b\n")
    assert git_dirty(tmp_path, paths=["sub"]) is True
    assert git_dirty(tmp_path, paths=["a.txt"]) is False


def test_an_ambient_git_dir_cannot_redirect_the_answer(tmp_path, monkeypatch):
    """`cwd` decides, not the environment — the hazard `git -C` does not protect against."""
    clean, dirty = tmp_path / "clean", tmp_path / "dirty"
    clean.mkdir()
    dirty.mkdir()
    _init_repo(clean)
    _init_repo(dirty)
    (dirty / "scratch.txt").write_text("scratch\n")
    monkeypatch.setenv("GIT_DIR", str(dirty / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(dirty))
    assert git_dirty(clean) is False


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


def test_tracked_matching_keeps_star_inside_one_segment_and_lists_only_the_index(
    tmp_path,
):
    _init_repo(tmp_path)
    for rel in (
        "roles/a/x.sh.j2",
        "roles/a/b/y.sh.j2",
        "comps/c/templates/z.sh.j2",
        "comps/c/templates/deep/w.sh.j2",
        "roles/a/notes.md",
    ):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("t\n")
        git("add", rel, cwd=tmp_path)
    (tmp_path / "roles" / "untracked.sh.j2").write_text("t\n")
    found = tracked_matching(tmp_path, "roles/**/*.sh.j2", "comps/*/templates/*.sh.j2")
    assert found == [
        tmp_path / "comps/c/templates/z.sh.j2",
        tmp_path / "roles/a/b/y.sh.j2",
        tmp_path / "roles/a/x.sh.j2",
    ]


def test_tracked_matching_reads_the_index_through_a_narrow_pathspec():
    """The affected-test table must see a pathspec, not a whole-index read, or any add selects the caller."""
    repo = "/repo"
    argv = ("git", *lib_git._ls_files_args(["k8s/roles/**/*.sh.j2", "hosts/*/x.sh.j2"]))
    specs = pathspec.listed_by([Start(argv, repo)], repo)
    assert specs == {
        pathspec.Spec("k8s/roles/**.sh.j2"),
        pathspec.Spec("hosts/*/x.sh.j2"),
    }


def test_tracked_matching_finds_a_literal_segment_after_a_double_star(tmp_path):
    _init_repo(tmp_path)
    rel = "hosts/components/c/templates/x.j2"
    (tmp_path / rel).parent.mkdir(parents=True)
    (tmp_path / rel).write_text("t\n")
    git("add", rel, cwd=tmp_path)
    assert tracked_matching(tmp_path, "hosts/**/templates/*.j2") == [tmp_path / rel]


def test_tracked_matching_leaves_out_only_files_below_a_skipped_directory(tmp_path):
    _init_repo(tmp_path)
    kept = ("roles/a/x.py", "roles/a/unittests/y.py", "roles/a/tests.py")
    for rel in (*kept, "roles/a/tests/z.py", "tests/w.py"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("t\n")
        git("add", rel, cwd=tmp_path)
    found = tracked_matching(tmp_path, "**/*.py", skip_dirs=("tests",))
    assert found == sorted(tmp_path / rel for rel in kept)


@pytest.mark.parametrize(
    ("globs", "kept"),
    [
        (("k8s/roles/**/templates/*.j2",), ["k8s/roles/a/templates/x.j2"]),
        (
            ("k8s/roles/**/templates/*.j2", "hosts/comps/**/*.j2"),
            ["hosts/comps/c/y.j2", "k8s/roles/a/templates/x.j2"],
        ),
    ],
    ids=["one-root", "two-roots"],
)
def test_a_skipped_directory_below_a_literal_one_leaves_the_other_files(
    tmp_path, globs, kept
):
    _init_repo(tmp_path)
    for rel in (
        "k8s/roles/a/templates/x.j2",
        "k8s/roles/archive/b/templates/x.j2",
        "k8s/roles/a/archive/templates/x.j2",
        "hosts/comps/c/y.j2",
        "hosts/comps/archive/y.j2",
        "hosts/comps/c/archive/y.j2",
    ):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("t\n")
        git("add", rel, cwd=tmp_path)
    found = tracked_matching(tmp_path, *globs, skip_dirs=("archive",))
    assert found == [tmp_path / rel for rel in kept]


def test_a_skipped_name_in_the_globs_own_directory_leaves_nothing(tmp_path):
    _init_repo(tmp_path)
    rel = "roles/tests/fixtures/x.py"
    (tmp_path / rel).parent.mkdir(parents=True)
    (tmp_path / rel).write_text("t\n")
    git("add", rel, cwd=tmp_path)
    assert tracked_matching(tmp_path, "roles/tests/**/*.py") == [tmp_path / rel]
    assert tracked_matching(tmp_path, "roles/tests/**/*.py", skip_dirs=("tests",)) == []


def test_tracked_matching_with_no_glob_does_not_read_the_index(tmp_path):
    """An empty pathspec lists every path, which the table records as a whole-index read."""
    assert tracked_matching(tmp_path / "not-a-checkout") == []


def test_a_skipped_directory_reaches_the_table_as_an_exclude():
    repo = "/repo"
    argv = ("git", *lib_git._ls_files_args(["k8s/**/*.py"], ["tests"]))
    specs = pathspec.listed_by([Start(argv, repo)], repo)
    assert specs == {pathspec.Spec("k8s/**.py", ("k8s/*/tests/*", "k8s/tests/*"))}
    (spec,) = specs
    assert spec.matches("k8s/roles/a/x.py")
    assert not spec.matches("k8s/roles/vault-mcp/tests/test_x.py")
