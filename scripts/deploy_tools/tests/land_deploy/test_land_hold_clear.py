"""`land.sh --clear-deploy-hold`: which holds a landing clears, when, and which it refuses.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_hold_clear.py
"""

from dataclasses import replace

import pytest

from _land_fakes import MERGE_SHA, Fakes
from _land_turn_fakes import HEAD, MERGED, OPEN, START_VIEW
from deploy_tools.land_lib.pin_reads import Unreadable
from deploy_tools.promote_lib.wait import HOLD_CAUSE, WaitResult, WaitVerdict

FAILED = "f" * 40
HOLD = f"{FAILED} failed=homepage,soak"
BACK = "sha256:" + "a" * 64
OTHER = "sha256:" + "b" * 64
FLAGS = ["--arm-merge", "--await-merge", "--clear-deploy-hold"]


def _ks(name, digest=BACK, ready="True"):
    return {
        "metadata": {"name": name},
        "status": {
            "conditions": [{"type": "Ready", "status": ready}],
            "lastAppliedRevision": f"prod@{digest}",
        },
    }


# The cluster after the reset, with the fix's own bundle published.
RESET = {"prod": BACK, "last-good": BACK, f"sha-{MERGE_SHA}": OTHER}
LISTED = [_ks("homelab"), _ks("homepage"), _ks("soak"), _ks("sonarr", OTHER, "False")]


def _fix(**fakes: object) -> Fakes:
    """A green pull request that changes a service, under a hold its landing may clear."""
    return replace(
        Fakes(
            gh_views={
                "state,title,body,reviewDecision": {
                    "state": "OPEN",
                    "title": "Fix homepage",
                    "body": "",
                },
                START_VIEW: {"isDraft": False, **OPEN},
                "state,mergeable,headRefOid": [OPEN, MERGED],
                "files,headRefOid": {
                    "files": [{"path": "k8s/roles/homepage/defaults/main.yml"}],
                    "headRefOid": HEAD,
                },
            },
            deploy_hold=HOLD,
            published=dict(RESET),
            kustomizations=LISTED,
            land_wait=[WaitResult(WaitVerdict.SETTLED, tags=("sonarr",))],
        ),
        **fakes,
    )


def _steps(calls) -> list[str]:
    """The merge, the clear, the dispatch and the promotion wait, in the order they ran."""
    steps = []
    for name, args, _ in calls:
        if name == "gh" and any(str(a).endswith("/merge") for a in args):
            steps.append("merge")
        elif name == "gh" and args[:2] == ("variable", "set"):
            steps.append(f"set {args[2]} {args[4]}")
        elif name == "gh" and args[:2] == ("workflow", "run"):
            steps.append(f"run {args[2]} {args[-1]}")
        elif name in ("await_ci", "land_wait"):
            steps.append(name)
    return steps


def test_the_hold_is_cleared_once_the_merged_fix_is_green_and_its_promotion_is_dispatched(
    land_run,
):
    rc, out, _, calls, _ = land_run(FLAGS, _fix())
    steps = _steps(calls)
    assert rc == 0
    assert steps[steps.index("merge") :] == [
        "merge",
        "await_ci",
        "set DEPLOY_HOLD none",
        f"run promote.yml sha={MERGE_SHA}",
        "land_wait",
    ]
    verdict = out.rstrip().splitlines()[-1]
    assert verdict.startswith("VERDICT: settled")
    assert f"cleared the DEPLOY_HOLD of {FAILED[:12]}" in verdict


def test_a_landing_without_the_flag_is_still_barred_by_the_hold(land_run):
    rc, _, _, calls, _ = land_run(FLAGS[:2], _fix())
    assert rc == 75
    assert "merge" not in _steps(calls)


@pytest.mark.parametrize(
    ("fakes", "why"),
    [
        ({"deploy_hold": "none"}, "there is no hold to clear"),
        ({"deploy_hold": f"{FAILED} unverified"}, "the operator clears it"),
        ({"deploy_hold": f"{FAILED} stateful=forgejo"}, "the operator clears it"),
        ({"deploy_hold": FAILED}, "the operator clears it"),
        ({"deploy_hold": f"{FAILED} failed="}, "the operator clears it"),
        ({"deploy_hold": None}, "the operator clears it"),
        ({"deploy_hold": Unreadable("gh timed out")}, "gh timed out"),
        ({"published": {"prod": OTHER, "last-good": BACK}}, "is not undone"),
        ({"published": {}}, "is not undone"),
        ({"published": {"prod": Unreadable("GHCR answered 503")}}, "answered 503"),
        ({"kustomizations": [_ks("homepage")]}, "lists no Kustomization `homelab`"),
        (
            {"kustomizations": [_ks("homelab"), _ks("homepage", ready="False")]},
            "homepage is not Ready on `last-good`",
        ),
        (
            {"kustomizations": [_ks("homelab", OTHER), _ks("homepage")]},
            "homelab is not Ready on `last-good`",
        ),
        ({"kustomizations": Unreadable("kubectl timed out")}, "kubectl timed out"),
    ],
    ids=[
        "no-hold",
        "unverified",
        "stateful",
        "commit-alone",
        "no-failed-name",
        "no-variable",
        "hold-unreadable",
        "prod-not-reset",
        "no-prod",
        "registry-unreadable",
        "no-root",
        "failed-name-still-failing",
        "root-on-another-bundle",
        "cluster-unreadable",
    ],
)
def test_any_other_hold_is_left_alone_and_the_fix_is_not_merged(land_run, fakes, why):
    rc, out, err, calls, _ = land_run(FLAGS, _fix(**fakes))
    steps = _steps(calls)
    assert rc == 1 and why in out + err
    assert "merge" not in steps
    assert not [s for s in steps if s.startswith("set")]


HELD = WaitResult(WaitVerdict.DEPLOY_FAILED, HOLD_CAUSE, "DEPLOY_HOLD holds it")


@pytest.mark.parametrize(
    ("fakes", "why"),
    [
        (
            {"published": {"prod": BACK, "last-good": BACK}},
            f"sha-{MERGE_SHA[:8]} is not published",
        ),
        (
            {"deploy_hold": [HOLD, HOLD, f"{FAILED} stateful=forgejo"]},
            "the operator clears it",
        ),
        (
            {"deploy_hold": f"{MERGE_SHA} failed=homepage"},
            f"did not merge after the failed commit {MERGE_SHA[:12]}",
        ),
        (
            {"is_ancestor_of": {MERGE_SHA: 1}},
            f"did not merge after the failed commit {FAILED[:12]}",
        ),
        ({"gh_merge_rc": [0, 1]}, "the write failed"),
    ],
    ids=[
        "fix-unpublished",
        "hold-changed",
        "the-failed-pr-itself",
        "an-older-pr",
        "write-failed",
    ],
)
def test_a_hold_that_may_not_be_cleared_after_the_merge_stays_and_the_verdict_says_so(
    land_run, fakes, why
):
    rc, out, _, calls, _ = land_run(FLAGS, _fix(land_wait=[HELD], **fakes))
    steps = _steps(calls)
    verdict = out.rstrip().splitlines()[-1]
    assert rc == 1 and "merge" in steps
    assert verdict.startswith("VERDICT: deploy-failed")
    assert "did not clear DEPLOY_HOLD" in verdict and why in verdict
    assert not [s for s in steps if s.startswith("run")]


def test_a_fix_whose_master_ci_is_red_leaves_the_hold(land_run):
    fakes = _fix(await_ci=[(0, "CI green"), (1, "CI RED")])
    rc, out, _, calls, _ = land_run(FLAGS, fakes)
    assert rc == 1 and "merge" in _steps(calls)
    assert "this landing did not clear DEPLOY_HOLD" in out.rstrip().splitlines()[-1]
    assert not [s for s in _steps(calls) if s.startswith("set")]


def test_a_failed_dispatch_leaves_the_command_that_promotes_the_fix(land_run):
    rc, out, _, _, _ = land_run(FLAGS, _fix(gh_merge_rc=[0, 0, 1]))
    verdict = out.rstrip().splitlines()[-1]
    assert rc == 0 and "cleared the DEPLOY_HOLD" in verdict
    assert "gh workflow run promote.yml" in verdict and f"sha={MERGE_SHA}" in verdict


def test_a_landing_that_goes_on_with_newer_code_still_clears_the_hold(land_run):
    """The renewed landing starts from this argv alone."""
    _, _, _, calls, _ = land_run(FLAGS, _fix(behind=True))
    [argv] = [args[0] for name, args, _ in calls if name == "renew"]
    assert "--clear-deploy-hold" in argv
    _, _, _, calls, _ = land_run(argv[2:], _fix())
    assert "set DEPLOY_HOLD none" in _steps(calls)
