"""The Plan health expressions over generated versions and statuses.

A k3s bump changes the Plans before Flux delivers the Kustomization's new spec, so the same
expressions must judge a Plan at any version. The example tests in test_plan_health_exprs.py
hold the pin and one other version. These draw both versions, and one explicit example is a
bumped Plan whose status still holds the pin. The property tests run under the
profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest k8s/roles/system-upgrade/tests/test_plan_health_exprs_properties.py
"""

from _plan_health import COMPLETE_TRUE, JOB_FAILED, PIN, RESOLVED, exprs, state
from hypothesis import assume, example, given
from hypothesis import strategies as st

CHECK = exprs()
numbers = st.integers(0, 40)
versions = st.builds("v1.{}.{}+k3s{}".format, numbers, numbers, st.integers(1, 3))
applying = st.lists(st.sampled_from(("daniel-box", "daniel-server")), unique=True)
complete = st.sampled_from((COMPLETE_TRUE, JOB_FAILED, RESOLVED))


def _plan(version: str, latest: str, condition: dict, nodes: list[str]) -> dict:
    status = {
        "latestVersion": latest.replace("+", "-"),
        "conditions": [condition],
        "applying": nodes,
    }
    return {"spec": {"version": version}, "status": status}


@given(versions)
def test_a_finished_upgrade_reads_current_at_any_version(version):
    assert state(CHECK, _plan(version, version, COMPLETE_TRUE, [])) == "Current"


@given(versions, applying)
def test_a_failed_job_reads_failed_at_any_version(version, nodes):
    assert state(CHECK, _plan(version, version, JOB_FAILED, nodes)) == "Failed"


@example(version="v1.99.0+k3s1", latest=PIN, condition=COMPLETE_TRUE, nodes=[])
@given(versions, versions, complete, applying)
def test_a_status_from_another_version_never_ends_the_check(
    version, latest, condition, nodes
):
    assume(version != latest)
    assert state(CHECK, _plan(version, latest, condition, nodes)) == "InProgress"
