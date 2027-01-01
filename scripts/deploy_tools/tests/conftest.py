"""Shared fixtures for the deploy-tools tests.

Keeps `land.sh`'s landing annotations out of the real syslog (see `_no_syslog`), and holds
the two fixtures every land_lib phase test drives: a Landing for one phase, and `land_run`
for the whole pipeline through land.main. The fakes they build on live in _land_fakes.py.

Run: uv run pytest scripts/deploy_tools/tests -k land
"""

import os
import shutil
import socket
import sys
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from _land_batch_fakes import GREEN, OWN, GitHub, head_of, ticket_of
from _land_fakes import (
    PRIMARY,
    Fakes,
    annotations,
    build_classifier,
    build_tools,
    make_landing,
)
from deploy_tools.land_lib import line, lock_files, options, tools
from lib import syslog_socket
from lib.proc_testing import fake_bin, path_with

LAND_ENV_KNOBS = (
    *options.ENV_KNOBS,
    tools.GATE_TMP_ROOT_ENV,
)


@pytest.fixture(autouse=True)
def _no_inherited_land_env(monkeypatch, tmp_path):
    """Clear the `LAND_*` knobs a caller's environment would otherwise decide a test with.

    `LAND_HERE` is set, so `land.main` and `land.sh` run the landing itself where they would
    start it from a checkout of the real origin/master.

    The unattended renovate agent runs with `LAND_REQUIRE_AUTHOR=app/renovate`
    (`renovate-agent.service.j2`), and every `git commit` it makes runs the prek `pytest`
    hook under that environment. The stubbed `gh` reports the author as `<unknown>`, so
    `land.sh` refused before making any git call and two tests in
    test_land_arm_merge_through_the_shim.py failed on the agent's own commit.

    Directory-wide and autouse for the reason `_no_syslog` gives: the modules that run the
    real `land.sh` against stubs are not a closed set, and each builds its subprocess
    environment from `os.environ`. A test that wants a knob set still sets it — a
    function-scoped fixture is torn down after the test body, not before it.
    """
    for name in LAND_ENV_KNOBS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(options.HERE_ENV, "1")
    # The default gate root is under the real home.
    monkeypatch.setenv(tools.GATE_TMP_ROOT_ENV, str(tmp_path / "land-gate-root"))


@pytest.fixture(autouse=True)
def _private_turn_and_slots(tmp_path_factory, monkeypatch):
    """Keep every landing a test starts off the host's real landing turn and landing slots."""
    monkeypatch.setenv(lock_files.TURN_DIR_ENV, str(tmp_path_factory.mktemp("turn")))


@pytest.fixture(autouse=True)
def _no_syslog(tmp_path_factory, monkeypatch) -> None:
    """Aim every landing's syslog line at a socket nothing listens on, so a test writes none.

    A landing sends one logfmt line to syslog on every verdict, the `die` paths included.
    Every test module here that runs the real script against a stubbed `gh` reached the
    host's syslog that way, shipped to Loki, and landed on the Landings dashboard beside
    real landings.

    Unredirected, fixtures flood the landing annotations in Loki: they were 84% of the board.
    They are not merely extra rows. They carry `pr=999`, `pr=939` and `pr=unknown` with
    `verdict=aborted`, so any group-by over the dashboard reports a landing failure rate
    dominated by tests that passed.

    Autouse and directory-wide rather than opt-in per test: the modules that run `land.sh`
    today are not a closed set, and one added later would silently start polluting again.
    Those modules build their subprocess env from `os.environ`, so the variable reaches them
    too. A send to the unbound path fails, and both callers of `Tools.logger` ignore a
    failed send. `test_land_annotation_is_intercepted` is the proof a landing honours it.
    """
    monkeypatch.setenv(
        syslog_socket.SYSLOG_SOCKET_ENV,
        str(tmp_path_factory.mktemp("syslog") / "unbound"),
    )


@pytest.fixture(autouse=True)
def verdict_record(tmp_path_factory, monkeypatch) -> Path:
    """Aim every landing's verdict record at a file of this test's own, and return its path.

    A landing appends to the per-user `verdict_log` on every exit, and `Tools()` defaults to the
    real writer, so without this a test run fills the operator's record with `pr=999` rows that
    `probe.py landing-verdicts` then reports as landings. Autouse for the reason `_no_syslog`
    gives; the env var reaches the modules that run the real `land.sh` too.
    """
    path = tmp_path_factory.mktemp("verdicts") / "landing-verdicts.jsonl"
    monkeypatch.setenv("LAND_VERDICT_LOG", str(path))
    return path


@pytest.fixture
def syslog_received(monkeypatch) -> Iterator[Callable[[], str]]:
    """Bind a datagram socket, aim `lib.syslog_socket` at it, and yield its reader.

    `mkdtemp` rather than `tmp_path`: an AF_UNIX path holds at most 108 bytes.
    """
    root = tempfile.mkdtemp(prefix="land-syslog-")
    path = os.path.join(root, "log")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    sock.bind(path)
    sock.setblocking(False)
    monkeypatch.setenv(syslog_socket.SYSLOG_SOCKET_ENV, path)

    def received() -> str:
        datagrams = []
        while True:
            try:
                datagrams.append(sock.recv(65536).decode())
            except BlockingIOError:
                return "\n".join(datagrams)

    yield received
    sock.close()
    shutil.rmtree(root)


@pytest.fixture
def landing():
    return make_landing


@pytest.fixture
def land_run(capsys, monkeypatch):
    """Run `land.main(argv)` against Fakes; (rc, stdout, stderr, calls, logline).

    `primary` is overridden because `Options` defaults it to the real primary checkout,
    which exists on the deploy host and not in CI -- and the pipeline refuses a primary
    that is not a directory. Pass `primary=` to drive that refusal.
    """
    from deploy_tools import land

    def run(
        argv: list[str],
        fakes: Fakes | None = None,
        primary: Path = PRIMARY,
        classifier=None,
    ):
        f = fakes or Fakes()
        tools, calls = build_tools(f)
        classifier = build_classifier(f, calls) if classifier is None else classifier
        if "--pr" not in argv and "--regate" not in argv:
            argv = [*argv, "--pr", "999"]
        real_parse = land.parse_args
        monkeypatch.setattr(
            land,
            "parse_args",
            lambda a, d: replace(real_parse(a, d), primary=primary),
        )
        rc = land.main(argv, tools=tools, classifier=classifier)
        cap = capsys.readouterr()
        logline = next(iter(annotations(calls)), "")
        return rc, cap.out, cap.err, calls, logline

    return run


@pytest.fixture(autouse=True)
def _no_syspath_leak():
    """Fail a test that leaves a new directory on `sys.path`.

    `host_lib`, `deploy_logic` and `bridge.common` are cross-role modules imported by BARE
    NAME, and they resolve through pytest's `pythonpath` rather than through a sibling file.
    A directory inserted at index 0 and left there therefore shadows them for every later
    test in the process. That is not hypothetical: `test_notify_never_raises_on_a_broken_host_lib`
    left a tmp_path holding a `host_lib.py` whose only line is `raise RuntimeError('boom')`,
    and `test_tick_ledger_report.py` -- a module the change never touched -- failed on it.

    Membership rather than list equality: re-inserting a path that is already there adds no
    new import candidate, and several modules here do that at import time.

    Directory-scoped rather than repo-wide on purpose. This is where the leak class was
    observed and where the bare-name imports concentrate; a repo-wide assertion would police
    suites that have never had the problem.
    """
    before = set(sys.path)
    yield
    added = [p for p in sys.path if p not in before]
    assert not added, (
        f"this test left {added} on sys.path; a later test importing a cross-role module "
        "by bare name would resolve against it. Remove the entry in a finally, or use "
        "monkeypatch.syspath_prepend."
    )


@pytest.fixture
def ssh_here(tmp_path, monkeypatch):
    """An `ssh` that runs the command it is given on this host, in place of the landing host."""
    stubs = fake_bin(
        tmp_path / "bin", ssh='#!/usr/bin/env bash\nexec sh -c "${@: -1}"\n'
    )
    monkeypatch.setenv("PATH", path_with(stubs))


@pytest.fixture
def batch_of(landing, tmp_path):
    """A draft's landing that holds the turn, with `drafts` standing in the line behind it.

    Returns the landing, the repository model and the line. `over` changes a PR as the
    repository shows it, by number.
    """

    def build(drafts=(), over=None, run=(GREEN,), opts=None, fakes=None, **github):
        flags = {"arm_merge": True, "await_merge": True}
        ln, calls = landing(fakes or Fakes(), **{**flags, **(opts or {})})
        the_line = line.here(tmp_path / "line")
        prs = {pr: {} for pr in (OWN, *drafts)}
        for pr, changes in (over or {}).items():
            prs[pr] = changes
        hub = GitHub(ln.tools, prs, run, **github)
        hub.calls = calls
        ln.tools = replace(
            ln.tools,
            gh_json=hub.gh_json,
            gh=hub.gh,
            await_ci=hub.await_ci,
            line=the_line,
        )
        ln.direct_merge_subject = "Own"
        for pr in drafts:
            the_line("join", pr, head_of(pr), ticket_of(pr))
        return ln, hub, the_line

    return build
