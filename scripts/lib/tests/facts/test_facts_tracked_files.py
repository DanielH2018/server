"""``citations.tracked_files``: the whole index, or only the paths its pathspecs match."""

from lib.facts.citations import tracked_files
from lib.git_testing import git, init_repo


def test_tracked_files_lists_only_tracked(tmp_path):
    init_repo(tmp_path)
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "x.txt").write_text("x\n")
    (tmp_path / "a" / "untracked.txt").write_text("y\n")
    git(tmp_path, "add", "a/x.txt")
    assert tracked_files(tmp_path) == frozenset({"a/x.txt"})


def _tracked_tree(tmp_path):
    init_repo(tmp_path)
    for rel in ("a/x.txt", "a/sub/y.md", "b/z.md", "top.md"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x\n")
    git(tmp_path, "add", "-A")
    return tmp_path


def test_tracked_files_lists_only_the_paths_its_specs_match(tmp_path):
    repo = _tracked_tree(tmp_path)
    assert tracked_files(repo, ["a/sub", "b/z.md", "gone.txt"]) == {
        "a/sub/y.md",
        "b/z.md",
    }
    assert tracked_files(repo, ["*.md"]) == {"a/sub/y.md", "b/z.md", "top.md"}


def test_tracked_files_with_no_spec_a_tracked_path_can_spell_lists_nothing(tmp_path):
    repo = _tracked_tree(tmp_path)
    assert tracked_files(repo, []) == frozenset()
    assert tracked_files(repo, [":(top)a", "a/../b", "/a", "a//x.txt", "[ab]"]) == set()


def test_tracked_files_lists_a_spec_past_the_first_batch(tmp_path):
    repo = _tracked_tree(tmp_path)
    absent = [f"n/{i:04}.txt" for i in range(1500)]
    assert tracked_files(repo, ["a/x.txt", *absent, "top.md"]) == {"a/x.txt", "top.md"}
