"""Tests for `probe.py readonly-rbac`.

The probe asserts that plain kubectl is still the read-only ServiceAccount. That guarantee is
what every agent session leans on — Ansible is meant to be the only write path to this cluster —
and nothing else notices if the RBAC widens.

The load-bearing case is `test_a_refused_control_is_inconclusive_not_a_pass`. A probe that only
checks DENIALS goes green for an account that can do nothing, because RBAC refuses it
everything. That is the `an-optimisation-can-land-green-and-be-inert` shape: passing for the
wrong reason, indistinguishable from passing for the right one.
"""

import argparse
import subprocess

import pytest

from diagnostics.probe_lib import readonly_rbac as ph
from lib import observability
from lib.exit_codes import PROBE_UNREADABLE

_CONTROLS_OK = {("get", "pods"): True, ("list", "deployments"): True}
_CONTROLS_REFUSED = {("get", "pods"): False, ("list", "deployments"): True}
_ALL_FORBIDDEN = {("get", "secrets"): False, ("create", "pods"): False}


def test_a_read_only_service_account_passes():
    text, code = ph.format_readonly_rbac(_ALL_FORBIDDEN, _CONTROLS_OK)
    assert code == 0 and "OK:" in text


def test_privilege_creep_fails_and_names_the_verb():
    denied = {("get", "secrets"): True, ("create", "pods"): False}
    text, code = ph.format_readonly_rbac(denied, _CONTROLS_OK)
    assert code == 1
    assert "FAIL" in text and "get secrets" in text
    assert "create pods" not in text.split("FAIL")[1], (
        "only the permitted verb is the finding"
    )


def test_a_refused_control_is_inconclusive_not_a_pass():
    """The whole reason the controls exist.

    Every denial reads `forbidden` here, which on its own is the healthy answer — but the
    control is refused too, so this account's denials prove nothing about the read-only one.
    Exit 75, distinct from both the pass and the creep.
    """
    text, code = ph.format_readonly_rbac(_ALL_FORBIDDEN, _CONTROLS_REFUSED)
    assert code == PROBE_UNREADABLE
    assert "INCONCLUSIVE" in text
    assert "get pods" in text


def test_an_inconclusive_run_outranks_creep():
    """If the tool cannot be trusted, a `PERMITTED` reading cannot be trusted either."""
    denied = {("get", "secrets"): True}
    _text, code = ph.format_readonly_rbac(denied, _CONTROLS_REFUSED)
    assert code == PROBE_UNREADABLE


def test_the_denied_set_covers_secrets_and_pod_writes():
    """A shrinking denial list would quietly stop checking. Pin what must be in it."""
    assert ("get", "secrets") in ph.READONLY_DENIED
    assert ("list", "secrets") in ph.READONLY_DENIED
    assert ("create", "pods") in ph.READONLY_DENIED
    assert ("delete", "pods") in ph.READONLY_DENIED


def test_the_controls_are_disjoint_from_the_denials():
    """A verb in both lists would make the probe assert two contradictory things."""
    assert not set(ph.READONLY_ALLOWED) & set(ph.READONLY_DENIED)


def test_can_i_asks_rbac_rather_than_attempting_the_write():
    """`create pods` must never be probed by creating a pod on a read-only cluster."""
    argv = ph.can_i_args("create", "pods", "homelab")
    assert argv[:2] == ["auth", "can-i"]
    assert "-n" in argv


def _can_i(unanswered=None):
    """A `kubectl` answering as RBAC does, whose connection drops on the `unanswered` verb."""

    def run(cluster, *args, **_):
        pair = args[2:4]
        if pair == unanswered:
            return subprocess.CompletedProcess(args, 1, "", "connection refused\n")
        if pair in ph.READONLY_ALLOWED:
            return subprocess.CompletedProcess(args, 0, "yes\n", "")
        return subprocess.CompletedProcess(args, 1, "no\n", "")

    return run


NS = argparse.Namespace(namespace="homelab", cluster="prod", dry_run=False)


def test_a_denied_verb_that_rbac_refuses_is_clean(capsys):
    assert ph.run_readonly_rbac(NS, run=_can_i()) == 0
    assert "OK:" in capsys.readouterr().out


@pytest.mark.parametrize("pair", ph.READONLY_DENIED, ids=" ".join)
def test_a_denied_verb_that_got_no_answer_is_unreadable(pair, capsys):
    """The controls passed first, and a dropped connection exits 1 as a denial does."""
    with pytest.raises(observability.Unreadable, match="connection refused"):
        ph.run_readonly_rbac(NS, run=_can_i(unanswered=pair))
    assert "OK:" not in capsys.readouterr().out
