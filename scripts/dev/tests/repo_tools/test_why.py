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
