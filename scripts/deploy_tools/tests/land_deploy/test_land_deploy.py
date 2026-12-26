"""Step 4: the fallback's derivation, whether a landing waits on the promotion, the verdicts of
one with no tag, the phase's stamps.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_deploy.py
"""

import pytest

from _land_fakes import MERGE_SHA, PRIMARY, Fakes
from deploy_tools.land_lib import deploy
from deploy_tools.land_lib.host_wait import HostTarget
from deploy_tools.land_lib.outcome import Outcome
from deploy_tools.land_lib.landing import Classification
from deploy_tools.land_lib.tools import Classifier
from deploy_tools.promote_lib.wait import WaitResult, WaitVerdict
from lib.git_testing import commit, git, init_repo


def _ready(landing, fakes=None, **opts):
    ln, calls = landing(fakes, **opts)
    ln.merge_sha = MERGE_SHA
    ln.ledger.t_ci = 2.0
    return ln, calls


@pytest.mark.parametrize(
    "fakes, verdict, code",
    [
        (Fakes(plane="initial_setup.yml --tags k3s"), "needs-manual-apply", 1),
        (Fakes(), "nothing-to-deploy", 0),
    ],
)
def test_no_tag_outcomes(landing, fakes, verdict, code):
    ln, _ = _ready(landing, fakes)
    ln.classification = Classification(plane=fakes.plane)
    with pytest.raises(Outcome) as exc:
        deploy.no_tag_outcome(ln)
    assert (exc.value.rc, exc.value.verdict) == (code, verdict)
    assert ln.ledger.cause == ""


def test_the_diff_fallback_derives_from_since_to_the_merge_in_the_primary_checkout(
    landing,
):
    path = "k8s/roles/sonarr/templates/deployment.yaml.j2"
    ln, calls = _ready(landing, Fakes(changed=f"{path}\n"), since="abc")
    ln.needs_diff = True
    deploy.derive_from_diff(ln)
    assert ln.resolved_tags == ["sonarr"]
    diff = ("diff", "--no-renames", "--name-only", f"abc..{MERGE_SHA}")
    assert ("git", diff, {"cwd": PRIMARY}) in calls


def test_a_role_to_role_move_derives_the_tag_of_the_role_that_lost_the_file(
    landing, tmp_path
):
    repo = init_repo(tmp_path / "repo")
    body = "".join(f"line {i}\n" for i in range(30))
    base = commit(repo, "base", **{"k8s/roles/sonarr/files/script.sh": body})
    (repo / "k8s/roles/radarr/files").mkdir(parents=True)
    git(
        repo,
        "mv",
        "k8s/roles/sonarr/files/script.sh",
        "k8s/roles/radarr/files/script.sh",
    )
    git(repo, "commit", "-q", "-m", "move", "--no-gpg-sign")
    ln, _ = _ready(landing, Fakes(), since=base)
    ln.merge_sha = "HEAD"
    ln.classifier = Classifier()
    ln.classification = Classification(declared=frozenset({"sonarr", "radarr"}))
    ln.git = lambda *args: git(repo, *args, check=False)
    ln.needs_diff = True
    deploy.derive_from_diff(ln)
    assert ln.resolved_tags == ["radarr", "sonarr"]


def test_a_diff_that_fails_ends_the_landing_naming_the_range(landing):
    ln, _ = _ready(landing, Fakes(changed_rc=128), since="abc")
    ln.needs_diff = True
    with pytest.raises(Outcome) as exc:
        deploy.derive_from_diff(ln)
    assert exc.value.rc == 1 and f"abc..{MERGE_SHA[:12]}" in exc.value.error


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


def test_deploy_phase_stamps_the_ledger_and_the_gated_tree(landing):
    applied = WaitResult(WaitVerdict.SETTLED, detail="1 applied", tags=("sonarr",))
    ln, _ = _ready(landing, Fakes(land_wait=[applied]))
    ln.flux_tags = ["sonarr"]
    deploy.deploy_phase(ln)
    assert ln.ledger.tags_label == "sonarr" and ln.ledger.t_deploy is not None
    assert ln.deployed_at == MERGE_SHA
