"""Fail any test that reaches the network, the cluster or the host.

Registered as a plugin from `addopts` in pyproject.toml, so it covers every `testpaths`
entry rather than one directory at a time.

## Why a plugin rather than another conftest fixture

`.claude/hooks/tests/conftest.py` and `scripts/deploy_tools/tests/conftest.py` each cover a few
calls in one directory, and each detects a leak only after it has run green for months.
This plugin makes the next leak a red test instead.

## How it works

Two probes, both installed before the first test runs:

1. `socket.socket.connect`/`connect_ex` raise on any non-loopback peer.
2. A stub directory goes FIRST on PATH holding recording no-op shims for the binaries this
   repo shells out to. A test that wants to stub one for itself prepends its own directory
   later and still wins, so only calls nothing else intercepted reach these.

Either probe firing fails the test that caused it, by nodeid, at teardown.

An exemption lifts BOTH probes. `pytest_runtest_setup` asks `_runs_against_live_infra` once
and writes the answer to `_state["exempt"]` in the same branch that picks the PATH, so the
socket probe and the shims cannot disagree. A `ui` marker that lifted the shims alone would
fail an in-process request with `LEAKGUARD: blocked a network connect to (...)`, a message
naming the guard but not the exemption meant to cover it. `guarded_connect` reads the flag as `is True`,
which keeps the guard on wherever no test owns the process: collection, session-scoped
fixtures, and the window before the first test's setup. Teardown deliberately leaves the flag
alone: pytest finalizes a wider-scoped `ui` fixture in whichever later test's teardown leaves
its scope, so clearing the flag would fire the guard inside that fixture's own teardown.

The teardown check wraps pytest's own teardown and runs after it. A failure raised before it
would leave the leaking test on pytest's setup stack, and the worker's next test would error
with "previous item was not torn down properly". A call a fixture makes while it finalizes
counts against the test being torn down.

**A call whose record cannot be written still fails its test.** The stub directory is under
`/tmp`, so a full filesystem can leave no room for the line. The
shim or probe then creates the empty `unrecorded` file, which takes no data block, and
teardown reports the lost record. `calls` starts with a blank line, so its first page is allocated
before any test runs and a short record fits in it on a full filesystem.

## Two rules that keep it from breaking CI

**Only a binary that already exists gets a shim.** Several tests skip on
`shutil.which("kubectl") is None`, which is how they stay green on a GitHub runner with no
cluster. Shimming a binary the host lacks would make `which` find it, turn the skip into a
run, and fail CI. So the shim set is intersected with what is actually installed.

**An allowlisted test runs with the real PATH.** The tests in `_LIVE_API_TESTS` exist to
run a real systemd unit or a real container; handing them a stub would leave them
passing while proving nothing, which is the failure mode this whole guard is about.

**A `ui`-marked test runs with the real PATH too.** `scripts/diagnostics/tests/ui_smoke/test_ui_smoke.py`
drives a real Chromium against this homelab's LAN routes, and its fixtures read the SOPS
`domain` and `grafana_admin_password` before anything renders. Reaching live infrastructure is
the test there, so a stubbed `sops` errors the whole tier in fixture setup
with `could not decrypt domain`. The exemption
keys on the marker rather than on nodeids because that tier is parametrized:
`test_grafana_dashboard_renders_its_panels` gains a nodeid every time a dashboard is enrolled,
so a nodeid allowlist would go stale on an enrollment instead of on a rename. `addopts` carries
`-m 'not ui and not image'`, so the `pytest` shards never reach this branch. The `image`
marker takes the same exemption and is run by `image-leg.yml` alone.

## The textfile directory points at a temp directory

`homelab-check-lib.sh`'s `write_check_textfile` writes `$TEXTFILE_DIR/<check>.prom` and
defaults to `/var/lib/node-exporter-textfile`, which node_exporter scrapes. On daniel-server
the deploy user can write there, so a test that ran a check script published its fake verdict
as a production metric. `pytest_configure` sets `TEXTFILE_DIR` to a directory under the
stub directory, overriding any exported value, so every child that inherits this process's
environment writes there.

A child given an environment built from scratch inherits nothing, so the plugin also wraps
`subprocess.Popen.__init__`. Every launch that passes `env=` gets each `CARRIED_VARS` entry
it does not set itself: `TEXTFILE_DIR`, `LEAKGUARD_CALLS` so a shim the child reaches
records the call, and the two recheck variables below.
The wrapper covers `subprocess.run`, `Popen`, `lib.proc_testing.run` and
asyncio's subprocesses alike, because all of them construct a `Popen`. A test that sets its
own `TEXTFILE_DIR` keeps it.

The wrapper also shims a hand-built `PATH`, such as `/usr/bin:/bin`, which would otherwise
reach the real `logger`, `curl` or `kubectl` with nothing recorded. It prepends a
directory holding a shim for each binary whose first match on the child's `PATH` is the real
binary, and for nothing else. A test's own stub earlier on that `PATH` still wins, and a binary
the `PATH` hides stays hidden. The `DECIDED:` marker at the wrapper has the reasoning.

A child started by absolute path, such as `/usr/bin/logger`, never consults `PATH` at all. The
wrapper swaps such a program for its shim when it names a shimmed binary in one of the
directories the real `PATH` lists, whether it arrives as `argv[0]` or as `executable`.
A program in any other directory, such as a test's own stub, runs as given. A `shell=True`
command string gets the same swap for each word naming such a path, such as
`"/usr/bin/logger x"`. The wrapper sees only the direct child, so a script that
hardcodes `/usr/bin/logger` and runs it itself would still reach the real binary. The
`scripts-run-no-shimmed-binary-by-hardcoded-path` row of
`tests/repo/census_rows/test_census_rows_text.py` refuses that path in every script a test can run,
unless it is only the default of a variable the test can set. A script that puts a fixed
directory ahead of the `PATH` it inherited, such as `export PATH="/usr/local/bin:${PATH}"`,
hides this stub directory the same way, and the `scripts-append-to-path-rather-than-prepend`
row refuses it. A script that replaces `PATH` outright drops the stub directory, and
the `scripts-keep-the-inherited-path-or-say-why` row refuses that unless an `allow` entry says
how each test that runs the script keeps its stubs first.

## A check script takes one reading, at once

A check that reads down waits a minute and reads again (`recheck_if_down`). `pytest_configure`
sets `HOMELAB_RECHECK=1`, so a script's first verdict stands, and `HOMELAB_RECHECK_S=0`, so
`host_lib`'s second reading waits for nothing. A test of the second reading passes its own
`HOMELAB_RECHECK=""`.

## What is deliberately NOT shimmed

`git` — too central to intercept safely. Every write verb targets a `tmp_path` repo through `git -C`, no child environment
carries `GIT_DIR`/`GIT_INDEX_FILE`, and every `clone`/`fetch` names a local `tmp_path` origin.

## The git hook variables are stripped, not shimmed

`git commit` exports `GIT_DIR` and `GIT_INDEX_FILE` to its hooks, and git resolves those
before `-C` or `cwd`. So a test that `prek`'s pytest hook runs, and that runs `git -C
<tmp_path> commit`, writes the REAL repository. This plugin strips them once, for every test,
at load. `GIT_HOOK_VARS` is the set and `strip_env` the seam `test_leakguard.py`
drives.

## The agent user's profile variables are stripped the same way

The `claude` agent user's login profile exports `RUN_HOOK_PROJECT_DIR` as its own clone, and
`scripts/dev/fanout_lib/account.py` reads it into `OWN` at import. The fan-out tests
assert the primary checkout, so run as the agent user they went red while CI
stayed green. A fixture cannot help, because the constant is computed at collection,
before any fixture runs. `AGENT_PROFILE_VARS` is the set, stripped at load with the git hook
variables, so every test reads the operator's defaults whichever user runs the suite. A test
that wants the agent user's value passes it explicitly, as `test_fanout_target.py` does.

A test that BUILDS a scratch repository needs two things this plugin cannot supply: a commit
identity, and `GIT_CONFIG_GLOBAL` pointed at the null device so this host's global SSH commit
signing stays out. `lib.git_testing` is that helper, and the
`tests-take-the-git-scrub-from-git-testing` row of
`scripts/tests/test_census_rows_test_modules.py` refuses a hand-rolled one.
"""

import os
import re
import shlex
import shutil
import socket
import subprocess
import tempfile
from collections.abc import Generator
from pathlib import Path

import pytest

# Every binary here leaves the process; a test needing one stubs it itself.
SHIMMED_BINARIES = (
    "at",
    "busctl",
    "crictl",
    "crontab",
    "ctr",
    "curl",
    "docker",
    "gh",
    "journalctl",
    "k3s",  # crictl, ctr and kubectl link to it; it can self-extract into ./data
    "kubectl",
    "logger",
    "mosquitto_pub",
    "notify-send",
    "nsenter",
    "rsync",
    "scp",
    "sops",
    "ssh",
    "systemctl",
    "systemd-run",
    "wget",
)

# Run with the real PATH: a stub would leave them green while checking nothing.
_LIVE_API_TESTS = frozenset(
    {
        "scripts/deploy_tools/tests/land_merge/test_land_detach.py::test_stopping_the_callers_unit_leaves_the_landing_running_to_its_verdict",
        # Restarts, stops and kills stand-in systemd user units.
        "hosts/lib/tests/components/test_pi_watchdog_dropin.py::test_a_restart_leaves_the_watchdog_daemon_running_and_a_stop_or_a_crash_starts_the_keepalive",
    }
)

# The marker `scripts/diagnostics/tests/ui_smoke/test_ui_smoke.py` carries, whose tests drive a live
# browser and read SOPS on purpose. Named here rather than spelled inline so the non-vacuity
# test can assert that module still carries it — see the module docstring.
_LIVE_MARKER = "ui"

# These reach the Docker socket and a registry on purpose.
_IMAGE_MARKER = "image"


def _runs_against_live_infra(item: pytest.Item) -> bool:
    """True for a test deliberately handed the real PATH — see the module docstring."""
    return (
        item.nodeid in _LIVE_API_TESTS
        or item.get_closest_marker(_LIVE_MARKER) is not None
        or item.get_closest_marker(_IMAGE_MARKER) is not None
    )


# Records the call so the failure message can name the argv. It runs builtins only: dash exits
# before the `printf` when it cannot fork.
_SHIM = """#!/bin/sh
printf '%s %s\\n' "${{0##*/}}" "$*" >> "$LEAKGUARD_CALLS" || : > {unrecorded}
echo "LEAKGUARD: ${{0##*/}} is stubbed during tests - see tests/leakguard.py" >&2
exit 127
"""

_state: dict[str, object] = {}

# Each redirects every git call in the process, including `-C` at a `tmp_path` repo.
GIT_HOOK_VARS = frozenset({"GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE"})


# Each swaps an operator path that a test asserts for the agent user's own.
AGENT_PROFILE_VARS = frozenset({"RUN_HOOK_PROJECT_DIR"})


def strip_env(environ, names) -> list[str]:
    """Remove every one of `names` from `environ`; returns the names removed, sorted."""
    removed = sorted(name for name in names if name in environ)
    for name in removed:
        del environ[name]
    return removed


# What the `Popen` wrapper copies into an explicit child `env` that lacks them, so a from-scratch
# child still writes its textfile under the stub dir and records a shim call.
CARRIED_VARS = (
    "TEXTFILE_DIR",
    "LEAKGUARD_CALLS",
    "HOMELAB_RECHECK",
    "HOMELAB_RECHECK_S",
)


def carry_vars(env, environ) -> dict[str, str]:
    """`env` as a new dict, plus each `CARRIED_VARS` entry `environ` has and `env` lacks."""
    carried = dict(env)
    for name in CARRIED_VARS:
        if name in environ:
            carried.setdefault(name, environ[name])
    return carried


def names_reaching_real(child_path: str, real_binaries) -> list[str]:
    """The names in `real_binaries` whose first match on `child_path` is the real binary.

    `real_binaries` maps a name to `_in_real_dir` of the binary this process would run. A name
    that resolves to anything else, such as a test's own stub, or to nothing, is left out.
    Returns them sorted.
    """
    return sorted(
        name
        for name, real in real_binaries.items()
        if (found := shutil.which(name, path=child_path)) is not None
        and _in_real_dir(found) == real
    )


def _in_real_dir(found: str) -> str:
    """`found` with its directory resolved and its own name kept.

    Resolving the directory makes `/bin/curl` equal `/usr/bin/curl` on a merged-usr host.
    Keeping the name unresolved makes a test's own symlink to the real binary, in a directory
    the test owns, count as the test's stub: it chose to run the real thing.
    """
    return os.path.join(
        os.path.realpath(os.path.dirname(found)), os.path.basename(found)
    )


# At import, not in a hook: the controller strips before xdist spawns workers.
strip_env(os.environ, GIT_HOOK_VARS | AGENT_PROFILE_VARS)


def _is_exempt() -> bool:
    """True while the running test is one `_runs_against_live_infra` exempted.

    `is True` rather than a truthiness test: an absent key means no test owns the process, and
    the guard must stay on there.
    """
    return _state.get("exempt") is True


def _is_loopback(address: object) -> bool:
    """True for anything that does not leave this host.

    A non-tuple address is an AF_UNIX path or similar, which is local by construction.
    """
    if not isinstance(address, (tuple, list)) or not address:
        return True
    host = address[0]
    if not isinstance(host, str):
        return True
    return host.startswith("127.") or host in {"::1", "localhost", "", "0.0.0.0"}


def _write_shim(shim: Path) -> None:
    """Write one shim, renaming it into place so a concurrent exec never sees a partial file."""
    partial = shim.with_name(f".{shim.name}.{os.getpid()}")
    partial.write_text(_SHIM.format(unrecorded=shlex.quote(str(_state["unrecorded"]))))
    partial.chmod(0o755)
    partial.replace(shim)


_STUB_PREFIX = "leakguard-"


def _is_stub_dir(entry: str) -> bool:
    """True for a leakguard stub directory, or a `subset/<names>` shim directory inside one.

    The root is recognised by its `mkdtemp` name AND the `calls` file `pytest_configure`
    writes there. A name match alone would also catch a checkout whose path merely contains a
    `leakguard-` directory, and drop its `.venv/bin` from the PATH every test runs with.
    """
    root = Path(entry)
    if root.parent.name == "subset":
        root = root.parent.parent
    return root.name.startswith(_STUB_PREFIX) and (root / "calls").is_file()


def without_stub_dirs(path: str) -> str:
    """`path` without any leakguard stub directory, an outer run's included.

    `test_leakguard.py` starts a nested pytest with a hand-built PATH, which the outer run's
    wrapper shims. Kept, those entries would make the nested run's exempt tests reach the outer
    shims, and its real binaries resolve to them. Matched by `_is_stub_dir` rather than by the
    temp directory, because the nested run need not share the outer run's `TMPDIR`.
    """
    return os.pathsep.join(
        entry for entry in path.split(os.pathsep) if not _is_stub_dir(entry)
    )


def _shim_dir_for(names: list[str]) -> Path:
    """A directory under the stub directory holding a shim for exactly `names`, made once."""
    stub_dir = _state["stub_dir"]
    assert isinstance(stub_dir, str)
    subset = Path(stub_dir) / "subset" / "+".join(names)
    subset.mkdir(parents=True, exist_ok=True)
    for name in names:
        if not (subset / name).exists():
            _write_shim(subset / name)
    return subset


def shim_hand_built_path(env: dict[str, str]) -> dict[str, str]:
    """`env` with a shim directory before its `PATH` for each name it would run for real.

    An `env` without `PATH` is read as `os.defpath`, the path a child resolves through then.
    Returns `env` itself when no name would reach the real binary.
    """
    real_binaries = _state.get("real_binaries")
    if not isinstance(real_binaries, dict):
        return env
    child_path = env.get("PATH", os.defpath)
    names = names_reaching_real(child_path, real_binaries)
    if not names:
        return env
    return {**env, "PATH": f"{_shim_dir_for(names)}:{child_path}"}


def shim_for_program(program, real_binaries, real_dirs, stub_dir: str) -> str | None:
    """The shim to run instead of `program`, or None to run `program` as given.

    `program` gets a shim only when it is an absolute path whose name is a key of
    `real_binaries` and whose directory, resolved, is one of `real_dirs`. A relative name goes
    through `PATH`, where the PATH prefix and `shim_hand_built_path` already cover it.
    """
    try:
        path = os.fsdecode(program)
    except TypeError:
        return None
    if not os.path.isabs(path):
        return None
    name = os.path.basename(path)
    if name not in real_binaries:
        return None
    if os.path.realpath(os.path.dirname(path)) not in real_dirs:
        return None
    return os.path.join(stub_dir, name)


# An absolute path at the start of a shell word: after whitespace, a quote, `=` or an operator.
_SHELL_WORD_PATH = re.compile(r"(?<![^\s;&|(`'\"=])/[^\s;&|()`'\"<>]+")


def shim_shell_command(command: str, real_binaries, real_dirs, stub_dir: str) -> str:
    """`command` with each word that `shim_for_program` would swap replaced by its shim.

    The string is not parsed as shell. Every word that names a real shimmed binary by absolute
    path is swapped, including one that is only an argument, such as `cat /usr/bin/logger`.
    """
    return _SHELL_WORD_PATH.sub(
        lambda m: (
            shim_for_program(m.group(0), real_binaries, real_dirs, stub_dir)
            or m.group(0)
        ),
        command,
    )


def shim_absolute_program(args: tuple, kwargs: dict) -> tuple[tuple, dict]:
    """`Popen`'s `args` and `kwargs` with an absolute real program swapped for its shim.

    With `executable` set, that is the program the kernel runs and `argv[0]` is only the name
    the child sees, so `executable` alone is swapped. A `shell=True` launch keeps its shell,
    and `shim_shell_command` swaps the absolute paths inside its command string.
    """
    real_binaries = _state.get("real_binaries")
    real_dirs = _state.get("real_dirs")
    stub_dir = _state.get("stub_dir")
    if (
        not isinstance(real_binaries, dict)
        or not isinstance(real_dirs, frozenset)
        or not isinstance(stub_dir, str)
    ):
        return args, kwargs
    if kwargs.get("shell"):
        return _shim_shell_launch(args, kwargs, real_binaries, real_dirs, stub_dir)
    if kwargs.get("executable") is not None:
        shim = shim_for_program(
            kwargs["executable"], real_binaries, real_dirs, stub_dir
        )
        return (
            (args, kwargs) if shim is None else (args, {**kwargs, "executable": shim})
        )
    if args:
        argv = args[0]
    elif "args" in kwargs:
        argv = kwargs["args"]
    else:
        return args, kwargs
    if isinstance(argv, (str, bytes, os.PathLike)):
        shim = shim_for_program(argv, real_binaries, real_dirs, stub_dir)
        swapped = shim
    elif argv:
        argv = list(argv)
        shim = shim_for_program(argv[0], real_binaries, real_dirs, stub_dir)
        swapped = [shim, *argv[1:]]
    else:
        return args, kwargs
    if shim is None:
        return args, kwargs
    if args:
        return (swapped, *args[1:]), kwargs
    return args, {**kwargs, "args": swapped}


def _shim_shell_launch(args, kwargs, real_binaries, real_dirs, stub_dir):
    """The `shell=True` half of `shim_absolute_program`: only a `str` command is rewritten.

    A list's first item is the command string and the rest are the shell's `$0` and on, so
    only that item is rewritten. A `bytes` command is left alone.
    """
    if args:
        command = args[0]
    elif "args" in kwargs:
        command = kwargs["args"]
    else:
        return args, kwargs
    if isinstance(command, str):
        swapped = shim_shell_command(command, real_binaries, real_dirs, stub_dir)
    elif isinstance(command, (list, tuple)) and command and isinstance(command[0], str):
        first = shim_shell_command(command[0], real_binaries, real_dirs, stub_dir)
        swapped = [first, *command[1:]]
    else:
        return args, kwargs
    if args:
        return (swapped, *args[1:]), kwargs
    return args, {**kwargs, "args": swapped}


def _install_shims(stub_dir: Path, real_path: str) -> list[str]:
    """Write a recording shim for each SHIMMED_BINARIES entry the host actually has.

    Returns the names shimmed. A binary the host lacks is skipped so that a
    `skipif(shutil.which(...) is None)` guard keeps skipping — see the module docstring.
    """
    installed = []
    for name in SHIMMED_BINARIES:
        if shutil.which(name, path=real_path) is None:
            continue
        _write_shim(stub_dir / name)
        installed.append(name)
    return installed


def pytest_configure(config: pytest.Config) -> None:
    stub_dir = Path(tempfile.mkdtemp(prefix=_STUB_PREFIX))
    calls = stub_dir / "calls"
    calls.write_text("\n")

    _state["stub_dir"] = str(stub_dir)
    _state["calls"] = calls
    _state["unrecorded"] = stub_dir / "unrecorded"
    _state["real_path"] = real_path = without_stub_dirs(os.environ.get("PATH", ""))
    _state["installed"] = installed = _install_shims(stub_dir, real_path)
    _state["real_binaries"] = {
        name: _in_real_dir(found)
        for name in installed
        if (found := shutil.which(name, path=real_path)) is not None
    }
    _state["real_dirs"] = frozenset(
        os.path.realpath(entry) for entry in real_path.split(os.pathsep) if entry
    )

    os.environ["LEAKGUARD_CALLS"] = str(calls)
    textfile_dir = stub_dir / "textfile"
    textfile_dir.mkdir()
    os.environ["TEXTFILE_DIR"] = str(textfile_dir)
    os.environ["HOMELAB_RECHECK"] = "1"
    os.environ["HOMELAB_RECHECK_S"] = "0"
    # lib.github_rest loads the host's installed gh_quota.py, which can predate its PYTEST_VERSION rule.
    os.environ["GH_QUOTA_MODE"] = "off"

    real_popen_init = subprocess.Popen.__init__

    # The wrapper runs only while a non-exempt test owns the process, as the PATH prefix in
    # `pytest_runtest_setup` does. `shim_absolute_program` follows the same rule for a child
    # started by absolute path: only a program in a real PATH directory is swapped.
    # DECIDED: the wrapper shims a hand-built PATH per binary, never by prepending the whole
    # stub directory, which would put every shim in FRONT of the test's own stubs. A name is
    # shimmed only when its first match on the child's PATH is the real binary.

    def carrying_popen_init(self, *args, **kwargs):
        # Every caller in this repo passes `env` by keyword; a positional one is not covered.
        if kwargs.get("env") is not None:
            kwargs["env"] = carry_vars(kwargs["env"], os.environ)
            if _state.get("exempt") is False:
                kwargs["env"] = shim_hand_built_path(kwargs["env"])
        if _state.get("exempt") is False:
            args, kwargs = shim_absolute_program(args, kwargs)
        real_popen_init(self, *args, **kwargs)

    subprocess.Popen.__init__ = carrying_popen_init

    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def guarded_connect(self, address):
        if not _is_loopback(address) and not _is_exempt():
            _record(f"socket connect {address!r}")
            raise RuntimeError(f"LEAKGUARD: blocked a network connect to {address!r}")
        return real_connect(self, address)

    def guarded_connect_ex(self, address):
        if not _is_loopback(address) and not _is_exempt():
            _record(f"socket connect_ex {address!r}")
            raise RuntimeError(f"LEAKGUARD: blocked a network connect to {address!r}")
        return real_connect_ex(self, address)

    socket.socket.connect = guarded_connect
    socket.socket.connect_ex = guarded_connect_ex


def pytest_unconfigure(config: pytest.Config) -> None:
    stub_dir = _state.get("stub_dir")
    if isinstance(stub_dir, str):
        shutil.rmtree(stub_dir, ignore_errors=True)


def _record(line: str) -> None:
    calls = _state.get("calls")
    unrecorded = _state.get("unrecorded")
    if not isinstance(calls, Path) or not isinstance(unrecorded, Path):
        return
    try:
        with calls.open("a") as handle:
            handle.write(line + "\n")
    except OSError:
        unrecorded.touch()


def _take_lost_record() -> bool:
    """True when a call since the last teardown could not be recorded; clears the marker file."""
    unrecorded = _state.get("unrecorded")
    if not isinstance(unrecorded, Path) or not unrecorded.exists():
        return False
    unrecorded.unlink()
    return True


def _marks() -> dict[str, int]:
    """Where the call record stood when each running test started, keyed by nodeid."""
    marks = _state.setdefault("marks", {})
    assert isinstance(marks, dict)
    return marks


def _calls_seen() -> list[str]:
    calls = _state.get("calls")
    if not isinstance(calls, Path) or not calls.exists():
        return []
    return [line for line in calls.read_text().splitlines() if line.strip()]


def pytest_runtest_setup(item: pytest.Item) -> None:
    stub_dir = _state.get("stub_dir")
    real_path = _state.get("real_path")
    if not isinstance(stub_dir, str) or not isinstance(real_path, str):
        return
    # Keyed by nodeid: teardown runs even when setup did not (a `skipif`, a raising fixture).
    _marks()[item.nodeid] = len(_calls_seen())
    # One decision, both probes. See the module docstring for why teardown does not clear it.
    exempt = _runs_against_live_infra(item)
    _state["exempt"] = exempt
    os.environ["PATH"] = real_path if exempt else f"{stub_dir}:{real_path}"


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item) -> Generator[None, None, None]:
    yield
    mark = _marks().pop(item.nodeid, None)
    if mark is None:
        return
    new = _calls_seen()[mark:]
    if _take_lost_record():
        new.append("a call that could not be recorded: is the temp directory full?")
    if not new:
        return
    joined = "\n  ".join(new)
    pytest.fail(
        f"LEAKGUARD: {item.nodeid} reached outside the test process:\n  {joined}\n\n"
        "Stub the call instead. `_fence_external_binaries` in `.claude/hooks/tests/conftest.py` is "
        "the established shape: a recording stub first on PATH, plus one test asserting the stub "
        "RECORDED a call so it cannot fail open. If the test is meant to hit a live API, add "
        "its nodeid to `_LIVE_API_TESTS` in tests/leakguard.py and say why in the "
        "module docstring.",
        pytrace=False,
    )
