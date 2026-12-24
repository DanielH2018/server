#!/usr/bin/env python3
"""Tests for postflight.py's runner shell: `main()` and the parser.

The per-check tests are in test_postflight.py. The curl transport, `core.get_status`, is
tested in test_probe.py. What lives here reaches no service and
decrypts nothing, so it needs none of that module's autouse stubs.

Run: uv run pytest scripts/diagnostics/tests/probe_landing/test_postflight_runner.py
"""

import socket

import pytest


from diagnostics import postflight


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
    only_checks(
        monkeypatch, [("9.3", "sonarr", lambda: postflight.check_arr_key("sonarr"))]
    )
    assert postflight.main([]) == 0


def test_one_failure_exits_nonzero(monkeypatch):
    only_checks(monkeypatch, [("9.1", "x", lambda: (postflight.FAIL, "broken"))])
    assert postflight.main([]) == 1


def test_check_raising_does_not_abort_the_run(monkeypatch):
    """One check blowing up must not hide the checks after it."""

    def boom():
        raise ValueError("bad json")

    only_checks(
        monkeypatch, [("9.1", "x", boom), ("9.2", "y", lambda: (postflight.OK, "fine"))]
    )
    assert postflight.main([]) == 1


def test_an_ok_check_prints_only_in_the_count(monkeypatch, capsys):
    """A row per passing check buried the failures."""
    only_checks(
        monkeypatch,
        [
            ("9.1", "x", lambda: (postflight.FAIL, "broken")),
            ("9.2", "y", lambda: (postflight.OK, "fine")),
        ],
    )
    assert postflight.main([]) == 1
    out = capsys.readouterr().out
    assert "broken" in out and "fine" not in out
    assert "1 of 2 §9 checks OK." in out


def test_a_run_with_a_skipped_check_does_not_claim_every_step_verified(
    monkeypatch, capsys
):
    only_checks(
        monkeypatch,
        [
            ("9.1", "x", lambda: (postflight.SKIP, "not deployed here")),
            ("9.2", "y", lambda: (postflight.OK, "fine")),
        ],
    )
    assert postflight.main([]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[-1] == "1 §9 check(s) skipped, so not verified."
    assert "All §9" not in out


def test_help_exits_zero_without_running_a_single_check(capsys, monkeypatch):
    # Pin the colour setting: Python 3.14's argparse colourises help when FORCE_COLOR is set and
    # splits `usage: ` into separate escape runs.
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    monkeypatch.setenv("NO_COLOR", "1")
    with pytest.raises(SystemExit) as exc:
        postflight.main(["--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "usage: postflight.py" in out
    assert not [status for status in ("[OK", "[FAIL", "[SKIP") if status in out]


def test_no_arguments_is_still_the_whole_interface():
    """The parse must not exit, or the no-argument sweep would stop working."""
    assert vars(postflight.build_parser().parse_args([])) == {}


def test_a_host_in_no_known_cluster_skips_its_kubectl_checks(monkeypatch, capsys):
    """The Pi is a node of neither cluster, so a kubectl-reaching check SKIPs, not FAILs.

    A raise here would count as the check's own verdict — `MissingKubectl` on the Pi, or
    `WrongCluster` on a node the table does not list — and fail the run.
    """
    stub_secret(monkeypatch)
    monkeypatch.setattr(socket, "gethostname", lambda: "daniel-pi")
    only_checks(
        monkeypatch, [("9.3", "sonarr", lambda: postflight.check_arr_key("sonarr"))]
    )
    assert postflight.main([]) == 0
    line = capsys.readouterr().out.splitlines()[0]
    assert line.startswith("[SKIP]")
    assert "daniel-pi is a node of no known cluster" in line
