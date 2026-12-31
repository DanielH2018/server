import pytest

from dev.why import main
from lib.git_testing import commit, init_repo

NOTE = "# DECIDED: six turns at most, because each spends API quota."
CUT = "# DECIDED: six turns at most, because of the quota."


@pytest.fixture
def repo(tmp_path):
    """A note written with its evidence, moved to another file, then cut to its ruling."""
    root = init_repo(tmp_path / "repo")
    old, new = root / "queue.sh", root / "queue.py"
    old.write_text(f"{NOTE}\n# Seven turns spent 1,700 calls an hour.\nTURNS=6\n")
    commit(root, "Cap the queue at six turns\n\nMeasured over one day of landings.")
    new.write_text(old.read_text())
    old.unlink()
    commit(root, "Port every script to Python")
    new.write_text(f"{CUT}\nTURNS = 6\n")
    commit(root, "Cut notes to the ruling")
    return root


def test_it_prints_the_first_note_and_message_across_a_move(repo, capsys):
    assert main([f"{repo}/queue.py:2"]) == 0
    out = capsys.readouterr().out
    first, later = out.split("Changed since")
    assert "Cap the queue at six turns" in first
    assert "| # Seven turns spent 1,700 calls an hour." in first
    assert "Measured over one day of landings." in first
    assert "Cut notes to the ruling" in later


def test_a_later_note_that_opens_like_an_older_one_names_its_own_commit(repo, capsys):
    later = "# DECIDED: six turns at most for the game servers, which one box runs."
    (repo / "games.py").write_text(f"{later}\nGAMES = 6\n")
    commit(repo, "Cap the game servers")
    assert main([f"{repo}/games.py:2"]) == 0
    own, older = capsys.readouterr().out.split("it may be another ruling")
    assert "Cap the game servers" in own and f"| {later}" in own
    assert "Cap the queue at six turns" in older
