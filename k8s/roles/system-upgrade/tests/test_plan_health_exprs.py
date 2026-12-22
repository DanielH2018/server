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

import re

import pytest
from _mini_cel import CelError, evaluate
from _plan_health import COMPLETE_TRUE, JOB_FAILED, RESOLVED, exprs, state

from lib import yaml_fast
from lib.json_types import as_object
from lib.k8s_roles import K8S_ROLES, role_defaults
from lib.repo_paths import SYSTEM_UPGRADE_DEFAULTS

PIN = str(
    as_object(
        yaml_fast.safe_load(SYSTEM_UPGRADE_DEFAULTS.read_text()),
        "system-upgrade defaults",
    )["k3s_version"]
)
STORED = PIN.replace("+", "-")
STALE = "v1.36.9-k3s1"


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


def test_complete_with_a_stale_version_reads_in_progress():
    assert state(exprs(), _plan(STALE, [COMPLETE_TRUE])) == "InProgress"


def test_complete_in_sucs_munged_form_reads_current():
    assert state(exprs(), _plan(STORED, [COMPLETE_TRUE])) == "Current"


def test_the_unmunged_pin_never_matches_what_suc_stores():
    assert state(exprs(), _plan(PIN, [COMPLETE_TRUE])) == "InProgress"


def test_a_stale_version_beside_an_old_job_failed_reads_in_progress_not_failed():
    assert state(exprs(), _plan(STALE, [JOB_FAILED])) == "InProgress"


def test_a_current_version_with_job_failed_reads_failed():
    assert state(exprs(), _plan(STORED, [JOB_FAILED], ["daniel-box"])) == "Failed"


def test_a_node_still_applying_reads_in_progress():
    assert state(exprs(), _plan(STORED, [RESOLVED], ["daniel-box"])) == "InProgress"
    # Complete=True with a node still listed as applying is the window before SUC clears it.
    assert (
        state(exprs(), _plan(STORED, [COMPLETE_TRUE], ["daniel-box"])) == "InProgress"
    )


def test_dropping_the_version_clause_would_read_a_stale_status_as_current():
    check = dict(exprs())
    check["current"] = check["current"].split(" && has(status.latestVersion)")[0]
    assert "latestVersion" not in check["current"]
    assert (
        state(check, _plan(STALE, [COMPLETE_TRUE])) == "InProgress"
    )  # inProgress catches it
    check["inProgress"] = "false"
    assert state(check, _plan(STALE, [COMPLETE_TRUE])) == "Current"
    assert state(exprs(), _plan(STALE, [COMPLETE_TRUE])) == "InProgress"


def test_a_check_that_started_before_the_bump_reads_the_bumped_plan_current():
    before_the_bump = exprs()
    bumped = {
        "spec": {"version": "v1.99.0+k3s1"},
        "status": {"latestVersion": "v1.99.0-k3s1", "conditions": [COMPLETE_TRUE]},
    }
    assert state(before_the_bump, bumped) == "Current"
    bumped["status"]["latestVersion"] = STORED
    assert state(before_the_bump, bumped) == "InProgress"


def test_the_evaluator_refuses_what_it_does_not_implement():
    with pytest.raises(CelError):
        evaluate("status.conditions.all(c, c.status == 'True')", _plan(STORED, []))
    with pytest.raises(CelError):
        evaluate("status.latestVersion == 'x'", {})


def test_the_checked_in_defaults_name_each_expression():
    defaults: dict = as_object(
        yaml_fast.safe_load(
            (K8S_ROLES / "system-upgrade" / "defaults" / "main.yml").read_text()
        ),
        "defaults/main.yml",
    )
    [check] = defaults["flux_health_check_exprs"]
    assert {"inProgress", "failed", "current"} <= set(check)


OBSERVED_MESSAGE = (
    "health check failed after 5m5.044785708s: failed early due to stalled resources: "
    "[Plan/system-upgrade/k3s-redproof status: 'Failed']"
)


DRILL_PLAN = {
    "metadata": {"name": "k3s-redproof", "namespace": "system-upgrade"},
    "spec": {"jobActiveDeadlineSecs": 300},
}


def _drill() -> dict:
    return DRILL_PLAN


def test_the_observed_red_names_the_drill_plan_and_the_failed_expression():
    meta = _drill()["metadata"]
    assert (
        f"Plan/{meta['namespace']}/{meta['name']} status: 'Failed'" in OBSERVED_MESSAGE
    )
    # 'Failed' is the `failed` expression's result, which the drill's Plan status produces.
    assert state(exprs(), _plan(STORED, [JOB_FAILED], ["daniel-box"])) == "Failed"


def test_the_observed_red_arrived_at_the_drill_deadline_not_at_the_timeout():
    found = re.search(r"after (\d+)m([\d.]+)s", OBSERVED_MESSAGE)
    assert found is not None, "the observed message states the elapsed time"
    elapsed = int(found[1]) * 60 + float(found[2])
    deadline = _drill()["spec"]["jobActiveDeadlineSecs"]
    found, problems = role_defaults(["system-upgrade"], K8S_ROLES)
    assert problems == []
    timeout = found["system-upgrade"].timeout
    assert timeout is not None
    timeout_minutes = int(timeout.removesuffix("m"))
    assert deadline <= elapsed < deadline + 120
    assert elapsed < timeout_minutes * 60 / 10
