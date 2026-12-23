"""A draft's affected tests, run on daniel-box while its landing waits for the turn.

A landing that waits in line with a draft head (`turn._wait`) starts one detached run of that
head's affected tests on `TURN_HOST` (`tools.spawn_host_tests`). The run costs no hosted runner slot, and its
red would reach the PR's author before the landing spends a turn on the hosted run. Seven
landings on 2026-11-27 failed on their own head, and CI's selection held each failing test
(`docs/archive/landing-speed.md`, *A check on drafts before the landing*).

THE RUN ONLY LOGS. ADR-0032 found four causes of a host verdict that differs from the hosted
one: the locale, tools the host has installed, a step only the workflow runs, and files only
the host has. The run removes two of them: it sets CI's locale and tests a clean checkout of
the merge with its own venv. The other two stay, so nothing reads the run's verdict but a
person measuring its false-red rate. Each run appends to `LOG_NAME`, beside the landing
verdict record (`verdict_log.default_path`). Its `host` line, with the failed node ids, is
written as soon as the tests end. A `hosted` line for the same PR and head follows once
`tools.ci_passed` reads CI's verdict, which a red hosted run usually gives before the landing
ends. A head with no `hosted` line keeps its verdict on GitHub, so a reader joining the two
reads the head's check-runs there; a head only a landing batch tested has none.

WHAT IT TESTS. A detached checkout of origin/master with the PR's head merged in, which is
the tree a pull-request run tests. The selection is the one CI's `pytest` legs make on a pull
request (`affected_table.select_since` from `HEAD^1`). A selection of the whole census, or of
more than `MAX_MODULES`, is skipped and logged: a whole run beside a landing holds about
2 GiB on daniel-box.

HOW MANY AT ONCE. At most `SLOTS` runs hold a slot lock at once (ADR-0032). A run that finds
every slot held logs `skipped` and does not queue. The pytest run itself then waits for one of the
host's test slots (`lib/run_slots.py`), inside `PYTEST_TIMEOUT_S`. A second run of the same PR and head exits
at once while one holds its lock (`run_lock_name`), which covers a landing that re-runs from a
fresh checkout. A new head of the PR gets a run of its own.

THE RUN OUTLIVES ITS LANDING. It runs in a transient user scope (`tools.spawn_host_tests`),
not in the landing's cgroup, so a lander unit that stops when its landing ends leaves it
running. A reboot still ends it: a run cut short in its tests logs no `host` line, and one
cut short while it polls CI logs no `hosted` line.

Usage: host_tests.py <pr> <head sha> <primary checkout>
"""

import contextlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from deploy_tools.land_lib import fresh, verdict_log
from deploy_tools.land_lib.serial_lock import LOCK_DIR, TURN_DIR_ENV
from deploy_tools.land_lib.tools import ci_passed as read_ci
from dev import pytest_shard
from dev.affected_lib import table as affected_table
from lib import flock, suite_tables
from lib.cli_help import answer_help
from lib.git import git as _git

LOG_NAME = "host-test-verdicts.jsonl"
SLOTS = 2
SLOT_NAMES = tuple(f"homelab-host-tests-slot-{n}.lock" for n in range(SLOTS))
# The selection CI's hook refuses a local run above; a larger one is close to a whole run.
MAX_MODULES = 300
# xdist workers per run; two runs at once stay inside daniel-box's cores.
WORKERS = 4
PYTEST_TIMEOUT_S = 1800
# DECIDED: one `ci_passed` read every 300 s for up to 3 h. A waiting draft's hosted run starts
# only once its landing takes the turn, and each read is one REST call.
HOSTED_POLL_S = 300
HOSTED_WAIT_S = 3 * 3600
# What a GitHub-hosted runner sets: ADR-0032's first cause of a host verdict that differs.
CI_ENV = {"LC_ALL": "C.UTF-8", "LANG": "C.UTF-8", "TZ": "UTC"}
# `lib.git.git` drops every GIT_* variable, so the merge commit's identity goes on its argv.
_IDENTITY = ("-c", "user.name=host-tests", "-c", "user.email=host-tests@localhost")

Git = Callable[..., subprocess.CompletedProcess[str]]
Pytest = Callable[[Path, Sequence[str]], subprocess.CompletedProcess[str]]


class Verdict(StrEnum):
    """What the host run found."""

    GREEN = "green"
    RED = "red"
    # The run could not give a verdict: no checkout, no merge, or pytest itself failed.
    ERROR = "error"
    SKIPPED = "skipped"


@dataclass(frozen=True)
class Result:
    """One host run's verdict, before the hosted verdict joins it."""

    verdict: Verdict
    why: str = ""
    failed: tuple[str, ...] = ()
    modules: int = 0
    seconds: int = 0


def log_path() -> Path:
    """`LOG_NAME` in the directory of the landing verdict record."""
    return verdict_log.default_path().parent / LOG_NAME


def lock_dir() -> Path:
    """`TURN_DIR_ENV` when set, which keeps a test off the real locks; else `LOCK_DIR`."""
    moved = os.environ.get(TURN_DIR_ENV)
    return Path(moved) if moved else LOCK_DIR


def checkouts_root() -> Path:
    """Where the run's checkouts go: on disk, beside the fresh landing checkouts."""
    return Path(fresh.LANDING_CACHE).expanduser() / "host-tests"


def failed_ids(output: str) -> tuple[str, ...]:
    """The node ids pytest's short summary names on its `FAILED` and `ERROR` lines."""
    ids = []
    for raw in output.splitlines():
        kind, _, rest = raw.partition(" ")
        if kind in ("FAILED", "ERROR") and rest:
            ids.append(rest.split(" - ", 1)[0].strip())
    return tuple(ids)


def run_pytest(
    checkout: Path, modules: Sequence[str], timeout_s: float = PYTEST_TIMEOUT_S
) -> subprocess.CompletedProcess[str]:
    """`modules` under pytest in `checkout`, with the checkout's own venv and CI's locale.

    Raises:
        subprocess.TimeoutExpired: The run, its wait for a test slot included, outlasted
            `timeout_s`. Every process it started has been killed.
    """
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("UV_PROJECT_ENVIRONMENT", "VIRTUAL_ENV")
    }
    env.update(CI_ENV)
    with subprocess.Popen(
        [
            "uv",
            "run",
            "--frozen",
            "python",
            "-m",
            "pytest",
            "-q",
            "-n",
            str(WORKERS),
            "-p",
            "no:cacheprovider",
            *modules,
        ],
        cwd=checkout,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    ) as proc:
        try:
            out, err = proc.communicate(timeout=timeout_s)
        except BaseException:
            # The whole group: killing `uv` alone leaves its pytest queued for a test slot.
            os.killpg(proc.pid, signal.SIGKILL)
            raise
    return subprocess.CompletedProcess(proc.args, proc.returncode, out, err)


def select(
    checkout: Path, fetch: Callable[[Path], str] = suite_tables.fetch
) -> affected_table.Selection:
    """The modules CI's pull-request legs select for the merge at `checkout`'s HEAD.

    The checkout is new, so it holds no affected-tests table until this fetches the stored one.
    """
    print(fetch(checkout))
    return affected_table.select_since(
        affected_table.load(suite_tables.affected_path(checkout)),
        "HEAD^1",
        pytest_shard.census(checkout),
        checkout,
    )


def merge_and_test(
    pr: str,
    head: str,
    checkout: Path,
    primary: Path,
    git: Git = _git,
    selection: Callable[[Path], affected_table.Selection] = select,
    pytest: Pytest = run_pytest,
    clock: Callable[[], float] = time.monotonic,
) -> Result:
    """Make the merge of `head` onto origin/master at `checkout`, and run its selection."""
    began = clock()
    for verb, step, cwd in (
        (
            "fetch",
            [
                "fetch",
                "--no-auto-maintenance",
                "-q",
                "origin",
                "master",
                f"refs/pull/{pr}/head",
            ],
            primary,
        ),
        (
            "worktree",
            ["worktree", "add", "-q", "--detach", str(checkout), fresh.BASE],
            primary,
        ),
        ("merge", [*_IDENTITY, "merge", "-q", "--no-ff", "--no-edit", head], checkout),
    ):
        done = git(*step, cwd=cwd, check=False, timeout=fresh.GIT_TIMEOUT_S)
        if done.returncode:
            why = (done.stderr or "").strip().splitlines()[-1:] or [""]
            return Result(Verdict.ERROR, f"git {verb} failed: {why[0]}")
    chosen = selection(checkout)
    if chosen.full or len(chosen.modules) > MAX_MODULES:
        return Result(
            Verdict.SKIPPED, f"selects {len(chosen.modules)} modules: {chosen.reason}"
        )
    if not chosen.modules:
        return Result(Verdict.GREEN, chosen.reason)
    try:
        done = pytest(checkout, chosen.modules)
    except subprocess.TimeoutExpired:
        return Result(Verdict.ERROR, f"pytest ran past {PYTEST_TIMEOUT_S}s")
    seconds = int(clock() - began)
    if done.returncode == 0:
        return Result(Verdict.GREEN, modules=len(chosen.modules), seconds=seconds)
    failed = failed_ids(done.stdout)
    if done.returncode == 1 and failed:
        return Result(Verdict.RED, "", failed, len(chosen.modules), seconds)
    tail = (done.stdout or done.stderr or "").strip().splitlines()[-1:] or [""]
    return Result(
        Verdict.ERROR,
        f"pytest exited {done.returncode}: {tail[0]}",
        modules=len(chosen.modules),
        seconds=seconds,
    )


def await_hosted(
    head: str,
    ci_passed: Callable[[str], bool | None],
    sleep: Callable[[float], None] = time.sleep,
) -> str | None:
    """`head`'s own hosted verdict, "green" or "red", read every `HOSTED_POLL_S`; None by the end."""
    for _ in range(HOSTED_WAIT_S // HOSTED_POLL_S):
        passed = ci_passed(head)
        if passed is not None:
            return "green" if passed else "red"
        sleep(HOSTED_POLL_S)
    return None


def record(pr: str, head: str, fields: dict[str, object]) -> None:
    """Append one line for `pr` at `head` to `log_path()`; a failed write is ignored.

    A run writes its `host` line as soon as its tests end, and a `hosted` line once it reads
    CI's verdict for the head. A reader joins the two on `pr` and `head`.
    """
    path = log_path()
    entry = {"pr": pr, "head": head, "at": int(time.time()), **fields}
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as fh:
            fh.write(json.dumps(entry) + "\n")


def run(
    pr: str,
    head: str,
    primary: Path,
    test: Callable[[str, str, Path, Path], Result] = merge_and_test,
    ci_passed: Callable[[str], bool | None] = read_ci,
    sleep: Callable[[float], None] = time.sleep,
    git: Git = _git,
) -> None:
    """Run `pr`'s host tests at `head` under a slot, log them, then log the hosted verdict."""
    directory = lock_dir()
    directory.mkdir(parents=True, exist_ok=True)
    mine = flock.lock_file(str(directory / run_lock_name(pr, head)))
    if mine is None:
        return
    try:
        slot = flock.lock_below([str(directory / n) for n in SLOT_NAMES], SLOTS)
        if slot is None:
            result = Result(Verdict.SKIPPED, f"{SLOTS} host runs already hold a slot")
        else:
            try:
                result = _in_checkout(pr, head, primary, test, git)
            finally:
                os.close(slot)
        record(
            pr,
            head,
            {
                "host": result.verdict.value,
                "why": result.why,
                "failed": list(result.failed),
                "modules": result.modules,
                "seconds": result.seconds,
            },
        )
        if result.verdict in (Verdict.GREEN, Verdict.RED):
            hosted = await_hosted(head, ci_passed, sleep)
            if hosted:
                record(pr, head, {"hosted": hosted})
    finally:
        os.close(mine)


def run_lock_name(pr: str, head: str) -> str:
    """The lock one run of `pr` at `head` holds, so a new head of the PR gets a run of its own."""
    return f"homelab-host-tests-pr-{pr}-{head[:12]}.lock"


def _in_checkout(
    pr: str,
    head: str,
    primary: Path,
    test: Callable[[str, str, Path, Path], Result],
    git: Git,
) -> Result:
    root = checkouts_root()
    try:
        root.mkdir(parents=True, exist_ok=True)
        fresh.sweep_dead_checkouts(primary, root, git)
        path = Path(tempfile.mkdtemp(prefix=fresh.CHECKOUT_PREFIX, dir=root))
    except OSError as exc:
        return Result(Verdict.ERROR, f"no checkout under {root}: {exc}")
    held = fresh._hold(path)
    try:
        return test(pr, head, path, primary)
    except Exception as exc:  # a run that raises still logs its line
        return Result(Verdict.ERROR, f"{type(exc).__name__}: {exc}")
    finally:
        fresh._remove(primary, path, git)
        os.close(held)


if __name__ == "__main__":
    answer_help(__doc__)
    run(sys.argv[1], sys.argv[2], Path(sys.argv[3]))
