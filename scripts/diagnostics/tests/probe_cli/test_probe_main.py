"""What `probe.main` hands a subcommand, the code it exits with, and its last stdout line.

1 is the verdict "the probe looked and saw something bad". A read that observed nothing about its
subject exits `PROBE_UNREADABLE` (75) with the failure on stderr, which tells a caller such as
land.sh to retry. A bad argument can never succeed on a retry, so it exits a usage code.

Each test drives the real code and stubs only the process boundary under it: `subprocess.run` for
kubectl, sops and curl, or a state directory in `tmp_path`.

Run: uv run pytest scripts/diagnostics/tests/probe_cli/test_probe_main.py
"""

import json
import os
import shutil
import subprocess

import pytest

from _probe_health_fixtures import current_checkout, fake_kubectl
from diagnostics import probe
from diagnostics.probe_lib import core, health, subcommands
from lib import kubectl, observability, proc_testing
from lib.exit_codes import (
    FAILED,
    OK,
    PROBE_NOT_APPLICABLE,
    PROBE_UNREADABLE,
    USAGE_ERROR,
)
from lib.exit_messages import verdict_line


def _completed(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


def _last_line(out):
    return out.rstrip("\n").splitlines()[-1]


def test_health_grades_the_cluster_it_was_asked_about(monkeypatch):
    seen = {}

    def run_health(container, **kwargs):
        seen.update(kwargs, container=container)
        return OK

    monkeypatch.setattr(subcommands.REGISTRY.get("health"), "func", run_health)
    assert probe.main(["health", "sonarr", "--cluster", "stage"]) == OK
    assert seen == {"container": "sonarr", "cluster": "stage"}


def _vip_placement_on(node, tmp_path, monkeypatch, *, reads):
    """`vip-placement`'s exit code on a kubectl whose one node is `node`.

    `reads` answers each kubectl call after the `get nodes` that identifies the cluster.
    """
    kubeconfig = tmp_path / "kubeconfig"
    kubeconfig.write_text("apiVersion: v1\n")
    monkeypatch.setenv("KUBECONFIG", str(kubeconfig))
    monkeypatch.setattr(shutil, "which", lambda name, path=None: f"/usr/bin/{name}")

    nodes = _completed(json.dumps({"items": [{"metadata": {"name": node}}]}))

    def run(argv, **_):
        return nodes if argv[-4:] == kubectl.nodes_args() else reads(argv)

    monkeypatch.setattr(subprocess, "run", run)
    return probe.main(["vip-placement"])


def test_a_kubectl_read_that_times_out_in_a_handler_exits_unreadable(
    tmp_path, monkeypatch, capsys
):
    def hang(argv):
        raise subprocess.TimeoutExpired(argv, 60.0)

    rc = _vip_placement_on("daniel-box", tmp_path, monkeypatch, reads=hang)
    assert rc == PROBE_UNREADABLE
    assert "timed out after 60.0 seconds" in capsys.readouterr().err


def test_wrong_cluster_refusal_from_a_handler_exits_unreadable(
    tmp_path, monkeypatch, capsys
):
    """`lib.kubectl.kubectl` refuses before it runs anything, so nothing about the VIPs was read."""

    def no_read(argv):
        raise AssertionError(f"read the wrong cluster: {argv}")

    rc = _vip_placement_on("daniel-stage", tmp_path, monkeypatch, reads=no_read)
    assert rc == PROBE_UNREADABLE
    assert kubectl.cluster_refusal("prod", "stage") in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv",
    [["vip-placement"], ["stray-claims"], ["readonly-rbac"], ["health", "sonarr"]],
    ids=lambda argv: argv[0],
)
@pytest.mark.parametrize("lacks", ["kubectl", "kubeconfig"])
def test_a_host_that_cannot_run_kubectl_exits_unreadable(
    argv, lacks, tmp_path, monkeypatch, capsys
):
    """On both routes: `health` is dispatched apart from the handler table."""
    found = None if lacks == "kubectl" else "/usr/bin/kubectl"
    monkeypatch.setattr(shutil, "which", lambda name, path=None: found)
    monkeypatch.setenv("KUBECONFIG", str(tmp_path / "absent"))
    monkeypatch.setattr(os, "access", lambda path, mode: False)
    monkeypatch.setattr(subprocess, "run", lambda argv, **_: _completed())
    assert probe.main(argv) == PROBE_UNREADABLE
    captured = capsys.readouterr()
    assert lacks in captured.err
    assert f"PROBE-VERDICT: unreadable (probe.py {argv[0]}, exit 75)" in captured.out


def test_health_unconfirmable_cluster_exits_unreadable(capsys):
    """A node read that named no known cluster (`served=None`) is a read that failed."""
    rc = health.run_health("authelia", cluster="prod", served=None)
    assert rc == PROBE_UNREADABLE
    assert kubectl.cluster_refusal("prod", None) in capsys.readouterr().err


def _health_when_reads_fail(stderr):
    """`health jellyfin` on a prod kubectl whose every read but the node list fails."""
    failed = _completed(returncode=1, stderr=stderr)
    return health.run_health(
        "jellyfin",
        served="prod",
        tools=fake_kubectl(lambda args: failed),
        stale_reason=current_checkout,
    )


def test_a_failed_kubectl_read_under_health_is_unreadable_not_missing(capsys):
    with pytest.raises(observability.Unreadable):
        _health_when_reads_fail("Unable to connect to the server: i/o timeout")
    captured = capsys.readouterr()
    assert "MISSING" not in captured.out
    assert "Unable to connect to the server" in captured.err


def test_a_notfound_kubectl_read_under_health_is_still_missing(capsys):
    stderr = 'Error from server (NotFound): deployments.apps "jellyfin" not found'
    assert _health_when_reads_fail(stderr) == FAILED
    assert "MISSING" in capsys.readouterr().out


SOPS_NO_KEY = "Failed to get the data key required to decrypt the SOPS file."


def _sops_fails(monkeypatch, config_dir):
    """Stub sops to fail and point every age key source this user could hold at `config_dir`."""
    for name in (
        "SOPS_AGE_KEY",
        "SOPS_AGE_KEY_FILE",
        "SOPS_AGE_KEY_CMD",
        "SOPS_AGE_SSH_PRIVATE_KEY_FILE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_dir))

    def run(argv, **_):
        if "--extract" in argv:
            return _completed(returncode=1, stderr=SOPS_NO_KEY + "\n")
        return _completed("{}")

    monkeypatch.setattr(subprocess, "run", run)


def test_sops_read_without_an_age_key_names_the_cause_and_the_operator(
    tmp_path, monkeypatch, capsys
):
    """The `claude` user holds no age key, so `ha state` says so and sends it to the operator."""
    _sops_fails(monkeypatch, tmp_path)
    assert probe.main(["ha", "state", "fan.tower_fan"]) == PROBE_UNREADABLE
    err = capsys.readouterr().err
    assert "holds no age key" in err
    assert "operator" in err
    assert "docs/claude/sessions/claude-agent-user.md" in err
    assert SOPS_NO_KEY in err


def test_sops_read_with_an_age_key_does_not_blame_a_missing_key(
    tmp_path, monkeypatch, capsys
):
    """A user with keys.txt whose decrypt still fails gets sops' own error, not the no-key one."""
    keys = tmp_path / "sops" / "age" / "keys.txt"
    keys.parent.mkdir(parents=True)
    keys.write_text("AGE-SECRET-KEY-PLACEHOLDER\n")
    _sops_fails(monkeypatch, tmp_path)
    assert probe.main(["ha", "state", "fan.tower_fan"]) == PROBE_UNREADABLE
    err = capsys.readouterr().err
    assert "holds no age key" not in err
    assert SOPS_NO_KEY in err


@pytest.mark.parametrize(
    "body",
    ["null", '{"status": "error", "errorType": "bad_data", "error": "parse error"}'],
    ids=["null", "error-envelope"],
)
@pytest.mark.parametrize(
    "argv",
    [["metric", "up"], ["loki-query", '{app="x"}'], ["targets"], ["targets", "--pi"]],
)
def test_a_body_that_is_no_success_envelope_exits_temp_fail(monkeypatch, argv, body):
    monkeypatch.setattr(subprocess, "run", lambda cmd, *a, **k: _completed(body))
    assert probe.main(argv) == PROBE_UNREADABLE


def test_a_failed_config_get_exits_temp_fail_with_the_failure_on_stderr(
    monkeypatch, capsys
):
    failed = _completed(returncode=6, stderr="curl: (6) Could not resolve host: ha")
    monkeypatch.setattr(subprocess, "run", lambda argv, **_: failed)
    with pytest.raises(observability.Unreadable):
        core.config_get("https://ha.local.example.test/api/states", 'header = "X: y"')
    assert "Could not resolve host" in capsys.readouterr().err


def test_bad_since_exits_usage_error():
    assert probe.main(["builder", "--since", "3x"]) == USAGE_ERROR


def test_health_not_applicable_renders_a_skip_verdict():
    """detach_notify grades a skip from this code, never from health's wording."""
    line = verdict_line(
        "scripts/diagnostics/probe.py",
        PROBE_NOT_APPLICABLE,
        "probe.py health, exit 3",
    )
    assert line == "PROBE-VERDICT: skip (probe.py health, exit 3)"


@pytest.mark.parametrize(
    "firing, code, verdict",
    [(("Watchdog",), OK, "ok"), (("Watchdog", "PiMemoryLow"), FAILED, "fail")],
    ids=["nothing-paging-is-ok", "a-critical-alert-is-fail"],
)
def test_monitors_ends_with_its_verdict(monkeypatch, capsys, firing, code, verdict):
    labels = {"service": "daniel-pi0", "severity": "critical"}
    result = [{"metric": {"alertname": name, **labels}} for name in firing]
    alerts = json.dumps({"status": "success", "data": {"result": result}})

    def run(argv, *args, **kwargs):
        # `k8s_endpoint` reads the domain from inventory, so `monitors` needs no age key.
        assert argv[0] != "sops", f"monitors decrypted: {argv}"
        # The other reads find no active silence and no alert held.
        return _completed(alerts if "ALERTS" in argv[-1] else "[]")

    monkeypatch.setattr(subprocess, "run", run)
    assert probe.main(["monitors"]) == code
    last = _last_line(capsys.readouterr().out)
    assert last == f"PROBE-VERDICT: {verdict} (probe.py monitors, exit {code})"


def test_a_probe_that_cannot_reach_prometheus_ends_with_the_unreadable_verdict(
    monkeypatch, capsys
):
    failed = _completed(returncode=7, stderr="curl: (7) Failed to connect")
    monkeypatch.setattr(subprocess, "run", lambda argv, *a, **k: failed)
    assert probe.main(["targets"]) == PROBE_UNREADABLE
    last = _last_line(capsys.readouterr().out)
    assert last == "PROBE-VERDICT: unreadable (probe.py targets, exit 75)"


def test_a_json_view_prints_no_verdict_line_after_its_document(
    capsys, monkeypatch, tmp_path
):
    """`--json` stdout is one document, so `jq` and an agent can parse it as one.

    `landing-verdicts` reads one local file and, through an `ssh` that fails here, no other
    host, so the run is real; whatever the file holds, stdout must still parse as JSON.
    """
    bin_dir = proc_testing.fake_bin(tmp_path, ssh="exit 255\n")
    monkeypatch.setenv("PATH", proc_testing.path_with(bin_dir))
    probe.main(["landing-verdicts", "--json"])
    json.loads(capsys.readouterr().out)


def test_a_message_exit_from_a_verdict_subcommand_is_a_failure_with_its_line(
    monkeypatch, capsys
):
    """`SystemExit("...")` skips the line unless main catches it, and is never 75.

    A config error cannot clear on a retry, so it is the `fail` verdict; a failed read raises
    `observability.Unreadable` at its own site instead.
    """

    def misconfigured(ns):
        raise SystemExit("k8s_namespace not found in group_vars")

    monkeypatch.setattr(subcommands.REGISTRY.get("landing"), "func", misconfigured)
    assert probe.main(["landing"]) == FAILED
    captured = capsys.readouterr()
    assert "k8s_namespace not found" in captured.err
    last = _last_line(captured.out)
    assert last == "PROBE-VERDICT: fail (probe.py landing, exit 1)"
