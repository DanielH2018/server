#!/usr/bin/env python3
"""The off-premises Healthchecks.io pings must stay honest.

WHY THIS IS A TEST AND NOT A COMMENT. Every on-prem heartbeat here writes a verdict
that Prometheus reads and Alertmanager pages on, and both run on the cluster those
heartbeats watch — so a cluster or WAN outage silences the verdict *and* the rule waiting
for it. The hc-ping.com calls exist purely to
be the signal that survives that, and they have two failure modes that leave a check
sitting green forever while nothing is actually watched:

1. `?create=1` auto-provisions a check from the slug in the URL. A typo therefore does
   not error — it silently creates a *different*, unwatched check, which then reads green
   because something is pinging it. The bad slug looks exactly like the good one.
2. Pinging the success endpoint unconditionally. Healthchecks.io alerts on silence and on
   an explicit `/fail`; a script that pings the bare URL whether or not it detected a
   problem reports "ran successfully" for every run, including the failing ones. That is
   strictly worse than no check, because it manufactures confidence.

Both produce a monitor that is green for the wrong reason, which is the one outcome this
whole mechanism is meant to prevent. A comment cannot catch the next one; this can.

Run: uv run pytest tests/services/monitor_bridge/test_healthchecks_pings.py
"""

import re
from pathlib import Path

import pytest
from _helpers import K8S_ROLES, REPO
from lib.git import tracked_matching
from _shell_render import rendered_shell_text


_COMPONENTS = REPO / "hosts" / "components"


PING_HOST = "hc-ping.com"


# Scanning every file pulls in the vendored collections' binaries and fails on their bytes.
SOURCE_SUFFIXES = {".j2", ".sh", ".py", ".yml", ".yaml"}


def _read(path: Path) -> str:
    """Source with whole-line comments dropped.

    The wiring documents both traps in prose next to the code that avoids them, so a raw
    text search matches the explanation as readily as a real violation. Comments are what
    the checks below must ignore.
    """
    lines = _read_raw(path).splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith("#"))


def _read_raw(path: Path) -> str:
    """A shell template's RENDERED text; every other file's source.

    A guard on a `*.sh.j2`'s source reads `{{ ... }}` wherever a value moved into a role
    default, and both failure modes this module exists to catch hide there: a URL assembled
    from a default carries neither a literal `create=1` nor a literal `/fail`, so
    `test_no_auto_provisioning` and `test_failure_is_reported` pass on text that says nothing.
    `_shell_render.rendered_shell_text` renders through the same gate that shellchecks
    these scripts, so what is asserted here is what the host runs.

    The routing is per file rather than a swap to `rendered_shell_texts()`: this census also
    covers the `.yml`, `.yaml`, `.sh` and `.py` that ship a ping, and `*.sh.j2` is the only
    class the shared renderer covers. Everything else keeps its source read.
    """
    rendered = _rendered_shell_template(path)
    return path.read_text(errors="ignore") if rendered is None else rendered


def _rendered_shell_template(path: Path) -> str | None:
    """`path`'s rendered text when it is a shell template the renderer can address, else None.

    The roster is keyed on a (plane, role, name) triple derived from
    `k8s/roles/<role>/templates/<name>.sh.j2` or
    `hosts/components/<role>/templates/<name>.sh.j2`, and `rendered_shell_text` RAISES for a
    triple it does not hold. So the shape is checked structurally first: a `*.sh.j2` outside
    that exact depth — one nested a directory deeper under `templates/` — reads as source
    rather than failing the whole census. `_shell_render` derives the plane and role from the
    same two parents, so a path that fails this test is one it could not address either.
    """
    if not path.name.endswith(".sh.j2"):
        return None
    if path.is_relative_to(_COMPONENTS):
        rel = (_COMPONENTS.name, *path.relative_to(_COMPONENTS).parts)
    elif path.is_relative_to(K8S_ROLES):
        rel = ("k8s", *path.relative_to(K8S_ROLES).parts)
    else:
        return None
    if len(rel) != 4 or rel[2] != "templates":
        return None
    return rendered_shell_text(rel[0], rel[1], rel[3])


def _ping_files() -> list[Path]:
    """Every file that builds or sends a Healthchecks.io ping."""
    sources = tracked_matching(
        REPO,
        *(
            f"{root}/**/*{suffix}"
            for root in ("k8s", "hosts/components")
            for suffix in SOURCE_SUFFIXES
        ),
        # A test's own fixtures are not ping wiring: one holding a `create=1` string would fail
        # `test_no_auto_provisioning`.
        skip_dirs=("collections", "tests"),
    )
    found = [path for path in sources if PING_HOST in _read(path)]
    assert found, f"no {PING_HOST} references found — did the ping wiring move?"
    return found


def _sending_files() -> list[Path]:
    """The subset that actually curls the ping, rather than only templating the URL.

    Backslash continuations are folded first, so a curl whose URL sits on the next line is still
    read as a sender.
    """
    return [
        path
        for path in _ping_files()
        if re.search(
            r"curl\b[^\n]*(HC_URL|\$url)",
            _read(path).replace("\\\n", " "),
        )
    ]


@pytest.mark.parametrize("path", _ping_files(), ids=lambda p: p.name)
def test_no_auto_provisioning(path: Path) -> None:
    """Bare slugs only — `create=1` turns a typo into an unwatched, permanently-green check."""
    assert "create=1" not in _read(path), (
        f"{path} auto-provisions its check. Create the check by hand in the console so a "
        f"typo'd slug 404s instead of silently creating a second check nobody watches."
    )


@pytest.mark.parametrize("path", _sending_files(), ids=lambda p: p.name)
def test_failure_is_reported(path: Path) -> None:
    """A ping that never hits /fail reports success on every run, failures included."""
    assert "/fail" in _read(path), (
        f"{path} pings Healthchecks.io but never appends /fail. Silence covers a dead host; "
        f"only /fail covers a host that is alive and reporting a problem."
    )


PING_SENDERS = frozenset(
    {
        "disk-health.sh.j2",
        "etcd-token-drift.sh.j2",
        "longhorn-backup-health.sh.j2",
    }
)


def test_the_ping_census_still_finds_every_sender() -> None:
    """Non-vacuity: the two checks below are parametrized over what this census returns."""
    assert PING_SENDERS <= {path.name for path in _sending_files()}


def test_every_ping_retries_a_connection_that_never_opened() -> None:
    """Plain `--retry` gives up at once on a failed DNS lookup or a refused connection.

    A ping sent once a day or once a week then misses its grace, and Healthchecks.io alerts on a
    host that is well.
    """
    retried = {
        path.name: all(
            "--retry-all-errors" in line
            for line in re.findall(
                r"^\s*(?!#).*\bcurl .*$", _read_raw(path).replace("\\\n", " "), re.M
            )
        )
        for path in _ping_files()
        if re.search(r"^\s*(?!#).*\bcurl ", _read_raw(path), re.M)
    }
    assert {"homelab-reboot.j2", "worktree-sweep.sh.j2"} | PING_SENDERS <= set(retried)
    assert [name for name, every in retried.items() if not every] == []


@pytest.mark.parametrize("path", _sending_files(), ids=lambda p: p.name)
def test_ping_is_optional(path: Path) -> None:
    """No configured key must leave the host exactly as it was — these are additive."""
    text = _read(path)
    guarded = re.search(r'-n "\$\{?HC_PING_KEY', text)
    assert guarded, (
        f"{path} sends a ping without first checking the key is non-empty. An "
        f"unconfigured host would curl a malformed URL on every run."
    )
