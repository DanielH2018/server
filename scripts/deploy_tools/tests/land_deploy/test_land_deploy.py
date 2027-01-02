"""The promotion phase: whether a landing waits on the promotion.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_deploy.py
"""

import pytest

from _land_fakes import MERGE_SHA, Fakes
from deploy_tools.land_lib import deploy
from deploy_tools.land_lib.host_wait import HostTarget
from deploy_tools.land_lib.outcome import Outcome
from deploy_tools.land_lib.landing import Classification


def _ready(landing, fakes=None, **opts):
    ln, calls = landing(fakes, **opts)
    ln.merge_sha = MERGE_SHA
    ln.ledger.t_ci = 2.0
    return ln, calls


BUILDER = "k8s/roles/sonarr/builder.py"


def _phase(landing, paths, fakes=None, **attrs):
    """What `deploy_phase` did for a PR changing `paths`: (its Outcome or None, the call names)."""
    ln, calls = _ready(landing, fakes)
    ln.classification = Classification(pr_paths=tuple(paths))
    for name, value in attrs.items():
        setattr(ln, name, value)
    try:
        deploy.deploy_phase(ln)
    except Outcome as outcome:
        return outcome, [name for name, *_ in calls]
    return None, [name for name, *_ in calls]


def test_a_pr_whose_bundle_did_not_move_ends_without_waiting_on_a_promotion(landing):
    outcome, calls = _phase(landing, [BUILDER], Fakes(bundle_moved=False))
    assert outcome is not None and (outcome.verdict, outcome.rc) == (
        "nothing-to-deploy",
        0,
    )
    assert "bundle_moved" in calls and "land_wait" not in calls


@pytest.mark.parametrize(
    "path",
    [
        "scripts/renderer/tests/test_images.py",
        "scripts/deploy_tools/README.md",
        "scripts/deploy_tools/land_lib/deploy.py",
        "scripts/deploy_tools/runbook_gates_lib/gate_runner.py",
        "hosts/lib/host_lib.py",
    ],
)
def test_a_file_no_promotion_loads_does_not_wait_on_one(landing, path):
    _, calls = _phase(landing, [BUILDER, path], Fakes(bundle_moved=False))
    assert "bundle_moved" in calls and "land_wait" not in calls


def test_an_unmoved_bundle_goes_on_to_the_host_wait_when_a_host_package_changed(
    landing,
):
    outcome, calls = _phase(
        landing,
        ["hosts/components/ups/files/x.sh"],
        Fakes(bundle_moved=False),
        host_targets=[HostTarget("daniel-box")],
    )
    assert outcome is None and "land_wait" not in calls


@pytest.mark.parametrize(
    "paths, attrs",
    [
        ([BUILDER, "scripts/deploy_tools/promote.py"], {}),
        ([BUILDER], {"needs_diff": True}),
        ([BUILDER], {"flux_tags": ["sonarr"]}),
    ],
    ids=["promotion-code", "truncated-file-list", "named-by-tags"],
)
def test_a_landing_that_an_unmoved_bundle_does_not_excuse_still_waits(
    landing, paths, attrs
):
    _, calls = _phase(landing, paths, Fakes(bundle_moved=False), **attrs)
    assert "land_wait" in calls and "bundle_moved" not in calls
