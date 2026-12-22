"""`slot_gate` queues pytest runs over the bound instead of running them all at once.

Run: uv run pytest tests/repo/suite/test_slot_gate.py
"""

import os
import subprocess
import sys
import time
from pathlib import Path

import slot_gate
from lib import run_slots

RUNS = 4
# Marks its run as admitted, then stays in its slot until the test creates `go`.
_MODULE = """import os, time
from pathlib import Path

def test_one():
    here = Path(os.environ["RUN_DIR"])
    mine = here / f"admitted-{os.getpid()}"
    mine.touch()
    while not (here / "go").exists():
        time.sleep(0.02)
    began = time.time()
    time.sleep(0.3)
    (here / f"span-{os.getpid()}").write_text(f"{began} {time.time()}")
"""


def _start(tmp_path: Path, name: str, *extra: str) -> subprocess.Popen[bytes]:
    """Start one pytest run of the module, its output in `<name>.out` and `<name>.err`."""
    roots = [Path(slot_gate.__file__).parent, Path(run_slots.__file__).parents[1]]
    with (tmp_path / f"{name}.out").open("w") as out:
        with (tmp_path / f"{name}.err").open("w") as err:
            return subprocess.Popen(
                [sys.executable, "-m", "pytest", "-p", "slot_gate"]
                + ["-p", "no:cacheprovider", "-c", str(tmp_path / "pytest.ini")]
                + [*extra, str(tmp_path / "test_one.py")],
                cwd=tmp_path,
                env={
                    **os.environ,
                    "PYTHONPATH": os.pathsep.join(map(str, roots)),
                    run_slots.DIR_ENV: str(tmp_path / "slots"),
                    "RUN_DIR": str(tmp_path),
                },
                stdout=out,
                stderr=err,
            )


def _suite(tmp_path: Path) -> None:
    (tmp_path / "slots").mkdir()
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tmp_path / "test_one.py").write_text(_MODULE)


def test_more_runs_than_slots_queue_and_all_pass(tmp_path):
    _suite(tmp_path)
    runs = {f"run{n}": _start(tmp_path, f"run{n}") for n in range(RUNS)}

    def waiting() -> list[str]:
        started = "waiting for a test slot ("
        return [n for n in runs if started in (tmp_path / f"{n}.err").read_text()]

    try:
        deadline = time.monotonic() + 60
        while len(waiting()) + len(list(tmp_path.glob("admitted-*"))) < RUNS:
            assert time.monotonic() < deadline, "a run was neither admitted nor queued"
            time.sleep(0.05)
        queued = waiting()
        assert RUNS - len(queued) <= len(run_slots.SLOT_NAMES)
        (tmp_path / "go").touch()
        codes = {name: proc.wait(timeout=60) for name, proc in runs.items()}
    finally:
        for proc in runs.values():
            proc.kill()
            proc.wait(timeout=30)

    assert set(codes.values()) == {0}, codes
    spans = [tuple(map(float, p.read_text().split())) for p in tmp_path.glob("span-*")]
    assert len(spans) == RUNS
    at_once = max(sum(b <= began < e for b, e in spans) for began, _ in spans)
    assert at_once <= len(run_slots.SLOT_NAMES)
    for name in queued:
        # A session that pipes the run through `tail` still reads how long it waited.
        summary = (tmp_path / f"{name}.out").read_text().splitlines()[-2:]
        assert "for a test slot" in "\n".join(summary)


def test_a_collect_only_run_takes_no_slot(tmp_path):
    _suite(tmp_path)
    assert _start(tmp_path, "listed", "--collect-only").wait(timeout=60) == 0
    assert not list((tmp_path / "slots").iterdir())
