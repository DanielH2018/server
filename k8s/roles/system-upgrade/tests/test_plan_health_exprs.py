"""The `system-upgrade` Kustomization reads a Plan's status through three CEL expressions (H6.1b).

SUC's Plan status has no `observedGeneration`, so Flux cannot tell a status that predates the
apply from a current one. The expressions compare `status.latestVersion` with the Plan's own
`spec.version` as SUC stores it, `+` replaced by `-`, and a missing field reads as stale. These
tests evaluate the rendered expressions against Plan fixtures with `_mini_cel`, a subset
evaluator. The repo holds no cel-go, so Flux's own evaluator is not run here: H6.1c's drill on
the live cluster is the proof of the reason strings and of the semantics this module assumes for
an absent `status`.

Run: uv run pytest k8s/roles/system-upgrade/tests/test_plan_health_exprs.py
"""

import pytest
from _mini_cel import CelError, evaluate
from _plan_health import COMPLETE_TRUE, PIN, RESOLVED, exprs, state


STORED = PIN.replace("+", "-")


def _plan(version=None, conditions=None, applying=None) -> dict:
    status: dict = {}
    if version is not None:
        status["latestVersion"] = version
    if conditions is not None:
        status["conditions"] = conditions
    if applying is not None:
        status["applying"] = applying
    return {"spec": {"version": PIN}, "status": status}


def test_a_plan_with_no_status_reads_in_progress():
    assert state(exprs(), {"spec": {"version": PIN}}) == "InProgress"
    assert state(exprs(), _plan()) == "InProgress"


def test_a_node_still_applying_reads_in_progress():
    assert state(exprs(), _plan(STORED, [RESOLVED], ["daniel-box"])) == "InProgress"
    # Complete=True with a node still listed as applying is the window before SUC clears it.
    assert (
        state(exprs(), _plan(STORED, [COMPLETE_TRUE], ["daniel-box"])) == "InProgress"
    )


def test_the_evaluator_refuses_what_it_does_not_implement():
    with pytest.raises(CelError):
        evaluate("status.conditions.all(c, c.status == 'True')", _plan(STORED, []))
    with pytest.raises(CelError):
        evaluate("status.latestVersion == 'x'", {})
