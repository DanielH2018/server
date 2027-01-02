#!/usr/bin/env python3
"""Tests for postflight.py's runner shell, `main()`.

The per-check tests are in test_postflight.py. The curl transport, `core.get_status`, is
tested in test_probe.py. What lives here reaches no service and
decrypts nothing, so it needs none of that module's autouse stubs.

Run: uv run pytest scripts/diagnostics/tests/probe_landing/test_postflight_runner.py
"""

import pytest

from diagnostics import postflight
from lib import observability


def only_checks(monkeypatch, checks):
    """Run `main()` over `checks` alone, so a test isn't at the mercy of the real registry."""
    monkeypatch.setattr(postflight, "CHECKS", checks)


def stub_secret(monkeypatch):
    """Every secret decrypts to a placeholder, for a check that reads one before it SKIPs."""
    monkeypatch.setattr(postflight, "secret", lambda name: (f"<{name}>", ""))


# `main([])`, not `main()`: argparse would read pytest's own flags from `sys.argv` and exit 2.
def test_a_workload_with_no_service_skips_not_fails(monkeypatch):
    def absent(name):
        raise postflight.Skip(f"{name} has no ClusterIP (does the Service exist?)")

    stub_secret(monkeypatch)
    monkeypatch.setattr(postflight, "service_ip", absent)
    only_checks(monkeypatch, [("sonarr", lambda: postflight.check_arr_key("sonarr"))])
    assert postflight.main([]) == 0


@pytest.mark.parametrize("error", [ValueError, observability.Unreadable])
def test_check_raising_does_not_abort_the_run(monkeypatch, capsys, error):
    """One check blowing up must not hide the checks after it."""

    def boom():
        raise error("bad json")

    only_checks(monkeypatch, [("x", boom), ("y", lambda: (postflight.OK, "fine"))])
    assert postflight.main([]) == 1
    assert "1 of 2 checks OK." in capsys.readouterr().out


def test_an_ok_check_prints_only_in_the_count(monkeypatch, capsys):
    """A row per passing check buried the failures."""
    only_checks(
        monkeypatch,
        [
            ("x", lambda: (postflight.FAIL, "broken")),
            ("y", lambda: (postflight.OK, "fine")),
        ],
    )
    assert postflight.main([]) == 1
    out = capsys.readouterr().out
    assert "broken" in out and "fine" not in out
    assert "1 of 2 checks OK." in out


def test_a_run_with_a_skipped_check_does_not_claim_every_step_verified(
    monkeypatch, capsys
):
    only_checks(
        monkeypatch,
        [
            ("x", lambda: (postflight.SKIP, "not deployed here")),
            ("y", lambda: (postflight.OK, "fine")),
        ],
    )
    assert postflight.main([]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[-1] == "1 check(s) skipped, so not verified."
    assert "All post-deploy" not in out
