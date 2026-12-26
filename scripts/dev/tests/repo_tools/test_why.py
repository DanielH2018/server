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


def test_each_marker_of_one_comment_is_its_own_note(repo, capsys):
    second = "# DECIDED: no retry, because a turn is not idempotent."
    (repo / "queue.py").write_text(f"{CUT}\n{second}\nTURNS = 6\n")
    commit(repo, "Refuse a retry")
    assert main([f"{repo}/queue.py:3"]) == 0
    assert "First written in" in (out := capsys.readouterr().out)
    assert out.splitlines()[0].endswith("Refuse a retry")
    assert "| # DECIDED: six turns" not in out


def test_a_jinja_note_prints_to_its_closing_mark(repo, capsys):
    (repo / "a.j2").write_text("{# DECIDED: LAN only.\n   WireGuard covers it. #}\nx\n")
    commit(repo, "Serve it on the LAN")
    assert main([f"{repo}/a.j2:1"]) == 0
    assert "| WireGuard covers it. #}" in capsys.readouterr().out


def test_a_note_in_no_commit_exits_1(repo, capsys):
    (repo / "queue.py").write_text("# DECIDED: a note nobody has committed.\nx = 1\n")
    assert main([f"{repo}/queue.py:1"]) == 1
    assert "no commit holds the note" in capsys.readouterr().err


@pytest.mark.parametrize("where", ["queue.py", "missing.py:1", "queue.py:99"])
def test_a_line_it_cannot_read_is_a_usage_error(repo, where):
    try:
        code = main([f"{repo}/{where}"])
    except SystemExit as stop:
        code = stop.code
    assert code == 64
