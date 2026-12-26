from dev.label_worktree import main
from lib.git_testing import init_repo
from lib.worktree_label import read_label


def _tree(tmp_path, name="agent-a1"):
    return init_repo(tmp_path / ".claude" / "worktrees" / name)


def _titles(**by_number):
    def read(*argv, **_kw):
        return {"title": by_number[f"n{argv[2]}"]}

    return read


def test_issue_numbers_label_the_tree_with_the_first_title(tmp_path):
    tree = _tree(tmp_path)
    rc = main(["1345", "1386"], cwd=tree, read=_titles(n1345="Fix the cert watcher"))
    assert rc == 0
    assert read_label(tree) == "#1345 Fix the cert watcher (+#1386)"


def test_a_checkout_outside_claude_worktrees_is_refused(tmp_path):
    primary = init_repo(tmp_path / "server")
    assert main(["--text", "x"], cwd=primary) == 64
    assert not (primary / ".claim").exists()
