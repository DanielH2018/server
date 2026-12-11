"""A poll for the landing turn from another host: one ssh session stands and tries the lock.

The ssh stub runs `turn._POLL` on this host, with the line and the lock under `tmp_path`, and
counts the commands it ran.

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_turn_poll.py
"""

import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

from _land_turn_fakes import land_in_turn, turn_landing
from deploy_tools.land_lib import line, turn
from deploy_tools.land_lib.outcome import say
from lib.proc_testing import fake_bin, path_with

HEAD = "a" * 40


@pytest.fixture
def commands(tmp_path, monkeypatch) -> Path:
    """An `ssh` that runs its command on this host; the file it returns gets a line per run."""
    count = tmp_path / "ssh-commands"
    count.touch()
    stubs = fake_bin(
        tmp_path / "bin",
        ssh=f'#!/usr/bin/env bash\necho ran >> {count}\nexec sh -c "${{@: -1}}"\n',
    )
    monkeypatch.setenv("PATH", path_with(stubs))
    return count


def _ran(commands: Path) -> int:
    return len(commands.read_text().splitlines())


def _poll(tmp_path, bulk: bool = False) -> turn._OneSession:
    reach = line.over_ssh("turn-host", tmp_path / "line")
    place = line.Place(reach, "7", say, lambda: bulk)
    return turn._OneSession(
        place, "turn-host", tmp_path / "line", tmp_path / "turn.lock", beat=0.1
    )


def test_a_poll_that_may_take_a_free_turn_stands_and_locks_in_one_ssh_command(
    tmp_path, commands
):
    line.here(tmp_path / "line")("join", "9", HEAD, "5")
    poll = _poll(tmp_path)
    answer, others = poll.stand(HEAD)
    held, after = poll.take()
    assert held is not None
    assert (answer, after) == (line.Answer(), line.Answer())
    assert [(p.pr, p.ticket) for p in others] == [("9", 5)]
    assert turn.try_take(tmp_path / "turn.lock") is None
    assert (tmp_path / "line" / "7").read_text().split()[0] == HEAD
    assert _ran(commands) == 1
    held()
    poll.close()
    free = turn.try_take(tmp_path / "turn.lock")
    assert free is not None
    free()


def test_a_bulk_landings_poll_marks_its_place_in_the_one_ssh_command(
    tmp_path, commands
):
    poll = _poll(tmp_path, bulk=True)
    poll.stand(HEAD)
    held, _ = poll.take()
    assert held is not None
    words = (tmp_path / "line" / "7").read_text().split()
    assert (words[0], words[2:]) == (HEAD, [line.BULK])
    assert _ran(commands) == 1
    held()
    poll.close()


def test_a_poll_whose_try_finds_the_turn_held_gets_no_lock(tmp_path, commands):
    holder = turn.try_take(tmp_path / "turn.lock")
    assert holder is not None
    poll = _poll(tmp_path)
    poll.stand(HEAD)
    assert poll.take() == (None, line.Answer())
    assert _ran(commands) == 1
    holder()


def test_a_poll_reads_the_answer_the_holder_wrote_after_its_stand(tmp_path, commands):
    poll = _poll(tmp_path)
    poll.stand(HEAD)
    # The holder merged this PR with its own, answered its place, and freed the turn.
    line.here(tmp_path / "line")("answer", "7", HEAD, line.MERGED, "312")
    held, answer = poll.take()
    assert held is not None
    assert answer == line.Answer(line.MERGED, 312)
    held()


def test_a_poll_whose_stand_fails_on_the_turn_host_still_takes_the_lock(
    tmp_path, commands, capsys
):
    # A file where the line's directory should be: the stand raises once ssh has connected.
    (tmp_path / "line").write_text("")
    poll = _poll(tmp_path)
    assert poll.stand(HEAD) == (line.Answer(), ())
    held, answer = poll.take()
    assert held is not None
    assert answer == line.Answer()
    assert turn.try_take(tmp_path / "turn.lock") is None
    assert "waiting for the turn without it" in capsys.readouterr().out
    held()


def test_a_poll_whose_turn_host_does_not_answer_raises_on_the_try(
    tmp_path, monkeypatch
):
    stubs = fake_bin(
        tmp_path / "bin",
        ssh="#!/usr/bin/env bash\necho 'ssh: no route' >&2\nexit 255\n",
    )
    monkeypatch.setenv("PATH", path_with(stubs))
    poll = _poll(tmp_path)
    assert poll.stand(HEAD) == (line.Answer(), ())
    with pytest.raises(OSError, match="ssh turn-host: ssh: no route"):
        poll.take()


def test_a_stand_whose_client_never_says_try_exits_without_the_lock(tmp_path):
    """A landing that dies between its stand and its try sends no close."""
    lock = tmp_path / "turn.lock"
    beat = 0.2
    args = [str(beat), str(tmp_path / "line"), str(lock), "join", "7", HEAD, ""]
    stand = subprocess.Popen(
        [sys.executable, "-c", turn._POLL, *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert stand.stdout and stand.stdout.readline().strip()
        started = time.monotonic()
        assert stand.wait(timeout=30) == 0
        assert time.monotonic() - started < 3 * beat + 2
        assert stand.stdout.read() == ""
        free = turn.try_take(lock)
        assert free is not None
        free()
    finally:
        stand.kill()
        stand.communicate()


def test_the_poll_script_compiles_under_a_hosts_own_python():
    system_python = Path("/usr/bin/python3")
    assert system_python.exists(), "no system python3 to stand for the turn host's"
    compiled = subprocess.run(
        [
            system_python,
            "-c",
            "import sys; compile(sys.argv[1], 'remote', 'exec')",
            turn._POLL,
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert compiled.returncode == 0, compiled.stderr


def test_a_landing_off_the_turn_host_takes_a_free_turn_in_one_ssh_command(
    landing, tmp_path, monkeypatch, capsys
):
    seen = tmp_path / "ssh-args"
    # The turn host's side of `turn._POLL`: the stand's reply, then `held` once told to try.
    stubs = fake_bin(
        tmp_path / "bin",
        ssh=(
            f"#!/usr/bin/env bash\nprintf '%s\\n' \"$@\" >> {seen}\necho '\"1\"'\n"
            'read -r said\n[ "$said" = try ] && echo held\ncat >/dev/null\n'
        ),
    )
    monkeypatch.setenv("PATH", path_with(stubs))
    monkeypatch.delenv(turn.TURN_DIR_ENV)
    ln, _ = turn_landing(landing)
    ln.tools = replace(ln.tools, try_turn=None, hostname=lambda: "daniel-server")
    land_in_turn(ln)
    assert seen.read_text().splitlines().count(turn.TURN_HOST) == 1
    assert "took the landing turn after 0s" in capsys.readouterr().out
