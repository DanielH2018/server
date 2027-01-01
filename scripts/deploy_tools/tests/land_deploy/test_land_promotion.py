"""A k8s tag lands through `promote`: the wait, and how each of its answers ends a landing.

ADR-0020 records how `land.sh` waits on the cluster. Every
boundary is a fake from `_land_fakes.py`; `promote.land_wait` itself is tested in
test_promote_land_wait.py.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_promotion.py
"""

import pytest
from dataclasses import replace

from _land_fakes import MERGE_SHA, Fakes
from deploy_tools.land_lib import land_flux, promotion
from deploy_tools.land_lib.outcome import PROMOTE_TIMEOUT_NOTE
from deploy_tools.land_lib.host_wait import HostTarget
from deploy_tools.promote_lib.wait import WaitResult, WaitVerdict
from lib.git_testing import commit, init_repo


def _names(calls):
    return [c[0] for c in calls]


# What land-wait answers when the changed set names headlamp.
SETTLED_HEADLAMP = WaitResult(
    WaitVerdict.SETTLED, detail="1 applied", tags=("headlamp",)
)


def _fakes(**kwargs: object) -> Fakes:
    """headlamp is flux-owned at the merge commit, and the PR reaches it alone."""
    fakes = Fakes(
        derived=(["headlamp"], "pr"),
        land_wait=[SETTLED_HEADLAMP],
    )
    return replace(fakes, **kwargs)


def test_a_tags_override_hands_its_flux_owned_tag_to_land_wait(land_run):
    """`--tags` is the operator's list, not a path derivation, so it reaches the wait."""
    _, _, _, calls, _ = land_run(["--tags", "headlamp"], _fakes())
    assert [c[1][:2] for c in calls if c[0] == "land_wait"] == [
        (MERGE_SHA, ["headlamp"])
    ]


def test_a_changed_set_name_flux_does_not_own_is_not_gated(land_run):
    """A widened set names every Kustomization; only an `owner: flux` tag reaches the gate."""
    widened = replace(SETTLED_HEADLAMP, tags=("headlamp", "flux-bootstrap"))
    _, _, _, calls, _ = land_run([], _fakes(land_wait=[widened]))
    assert [c[1] for c in calls if c[0] == "gate"] == [(["headlamp"],)]


@pytest.mark.parametrize(
    "path",
    [
        "docs/deploy/landing/landing.md",
        "k8s/roles/sonarr/CLAUDE.md",
        "scripts/lib/tests/test_x.py",
    ],
)
def test_a_pr_of_documents_and_tests_alone_waits_on_no_promotion(land_run, path):
    fakes = Fakes(
        gh_views={
            "files,changedFiles,headRefOid": {
                "files": [{"path": path}],
                "changedFiles": 1,
            }
        },
        derived=([], "pr"),
    )
    rc, out, _, calls, _ = land_run([], fakes)
    assert rc == 0 and "VERDICT: nothing-to-deploy" in out
    assert "land_wait" not in _names(calls)


# The PR also changes daniel-pi0's package, which the host wait after the promotion covers.
_AND_A_HOST = {
    "gh_views": {
        "files,changedFiles,headRefOid": {
            "files": [{"path": "hosts/daniel-pi0/package.yml"}],
            "changedFiles": 1,
        }
    },
    "host_targets": [HostTarget("daniel-pi0", armed=True)],
}


def test_a_held_promotion_is_deploy_failed_with_promote_held(land_run):
    """It names what else the PR owes, because no later step of the landing will."""
    held = WaitResult(
        WaitVerdict.DEPLOY_FAILED,
        "promote-held",
        "DEPLOY_HOLD holds abc",
        tags=("headlamp",),
        hold_sha="abc",
        hold_owner="other",
    )
    fakes = _fakes(land_wait=[held], plane="rotate it by hand", **_AND_A_HOST)
    rc, out, _, calls, logline = land_run([], fakes)
    assert rc == 1 and "VERDICT: deploy-failed" in out
    assert "DEPLOY_HOLD holds abc" in out
    assert "cause=promote-held" in logline and "tags=headlamp" in logline
    assert "gate" not in _names(calls)
    result = out.rstrip().splitlines()[-2]
    assert f" hold_sha=abc hold_owner=other merge={MERGE_SHA} " in result
    assert "it needs applying by hand: rotate it by hand" in out
    assert "it also changes the package of daniel-pi0" in out


def test_a_failed_soak_is_deploy_failed_with_soak_failed(land_run):
    """The red half is the mapping before D5.3b3, which labelled every `deploy-failed`
    `promote-held`."""
    failed = WaitResult(
        WaitVerdict.DEPLOY_FAILED,
        "soak-failed",
        "flux/soak reads failure",
        revision="d" * 40,
    )
    rc, out, _, calls, logline = land_run([], _fakes(land_wait=[failed]))
    assert rc == 1 and "VERDICT: deploy-failed" in out
    assert "flux/soak reads failure" in out and "soak failed on dddddddddddd" in out
    assert "cause=soak-failed" in logline and "promote-held" not in logline
    assert "gate" not in _names(calls)


def test_a_promotion_timeout_is_deferred_with_promote_timeout(land_run):
    timed_out = WaitResult(
        WaitVerdict.GAVE_UP, "promote-timeout", "no promotion covered it"
    )
    rc, out, _, _, logline = land_run([], _fakes(land_wait=[timed_out]))
    assert rc == 75 and "VERDICT: deferred" in out
    assert "cause=promote-timeout" in logline
    # The note `land_probe` reads to report this deferral as `gave-up`, a resume point.
    assert PROMOTE_TIMEOUT_NOTE in out


def test_an_unreadable_cluster_is_deferred_with_gate_unreadable(land_run):
    """`land_probe` reads the cause as a resume point; the timeout note would mislead."""
    unreadable = WaitResult(
        WaitVerdict.GAVE_UP, "gate-unreadable", "this host cannot read the cluster"
    )
    rc, out, _, _, logline = land_run([], _fakes(land_wait=[unreadable]))
    assert rc == 75 and "VERDICT: deferred" in out
    assert "cause=gate-unreadable" in logline
    assert "this host cannot read the cluster" in out
    assert PROMOTE_TIMEOUT_NOTE not in out


def test_a_suspended_tag_is_nothing_to_deploy_without_a_gate(land_run):
    suspended = WaitResult(
        WaitVerdict.SUSPENDED, "promote-suspended", "headlamp is suspended"
    )
    rc, out, _, calls, _ = land_run([], _fakes(land_wait=[suspended]))
    assert rc == 0 and "VERDICT: nothing-to-deploy" in out
    assert "headlamp is suspended" in out
    assert "gate" not in _names(calls)


SUSPENDED_HEADLAMP = WaitResult(
    WaitVerdict.SUSPENDED,
    "promote-suspended",
    "headlamp is suspended",
    suspended=("headlamp",),
    tags=("headlamp",),
)


def test_a_suspended_tag_with_a_plane_owed_is_needs_manual_apply(land_run):
    fakes = _fakes(
        land_wait=[SUSPENDED_HEADLAMP], plane="rotate it by hand", **_AND_A_HOST
    )
    rc, out, _, calls, _ = land_run([], fakes)
    assert rc == 1 and "VERDICT: needs-manual-apply" in out
    assert "it needs applying by hand: rotate it by hand" in out
    assert "it also changes the package of daniel-pi0" in out
    assert "gate" not in _names(calls)


def test_a_suspended_tag_with_a_host_package_still_waits_for_the_host(land_run):
    fakes = _fakes(land_wait=[SUSPENDED_HEADLAMP], **_AND_A_HOST)
    rc, out, _, calls, _ = land_run([], fakes)
    assert rc == 0 and "VERDICT: settled" in out
    assert "hosts: daniel-pi0" in out
    assert "did not wait" not in out
    assert "wait_for_hosts" in _names(calls)
    assert [c[1] for c in calls if c[0] == "gate"] == [([],)]


def test_a_settled_wait_that_names_a_suspended_tag_gates_the_rest(land_run):
    settled = WaitResult(
        WaitVerdict.SETTLED,
        detail="3 applied",
        suspended=("headlamp",),
        tags=("headlamp", "texbrain"),
    )
    fakes = _fakes(
        derived=(["headlamp", "texbrain"], "pr"),
        land_wait=[settled],
    )
    rc, out, _, calls, _ = land_run([], fakes)
    assert rc == 0 and "VERDICT: settled" in out
    assert [c[1] for c in calls if c[0] == "gate"] == [(["texbrain"],)]


def test_a_tag_the_applied_bundle_no_longer_lists_is_not_gated(land_run):
    """The merge commit still declares texbrain, so only the wait's tags can leave it out."""
    fakes = _fakes(k8s_tags={MERGE_SHA: {"headlamp", "texbrain"}})
    rc, out, _, calls, logline = land_run(["--tags", "headlamp,texbrain"], fakes)
    assert rc == 0 and "VERDICT: settled" in out
    assert [c[1] for c in calls if c[0] == "gate"] == [(["headlamp"],)]
    assert "tags=headlamp " in logline


def test_an_unreadable_ownership_map_after_the_wait_gates_every_changed_name(land_run):
    """Asked too much, a gate fails loudly; asked too little, it passes over a broken tag."""
    fakes = _fakes(
        derived=([], "pr"),
        k8s_tags={MERGE_SHA: ValueError("services.yml is not a mapping")},
    )
    rc, out, _, calls, _ = land_run([], fakes)
    assert rc == 0 and "gating every changed name" in out
    assert [c[1] for c in calls if c[0] == "gate"] == [(["headlamp"],)]


def test_an_unreadable_k8s_entry_list_deploys_nothing(land_run):
    fakes = _fakes(k8s_tags={MERGE_SHA: ValueError("host_vars does not parse")})
    rc, out, _, calls, _ = land_run([], fakes)
    assert rc == 1 and "VERDICT: refused" in out
    assert "could not read which tags Flux applies" in out
    assert "k8s_tags_at" in _names(calls)
    assert "land_wait" not in _names(calls)


def test_a_landing_deadline_caps_the_promotion_wait(land_run, monkeypatch):
    """`LAND_DEADLINE` less what the landing spent and the reserve for the gate; unset, no cap."""
    _, _, _, calls, _ = land_run([], _fakes())
    assert [c[1][3:5] for c in calls if c[0] == "land_wait"] == [(None, 0)]

    monkeypatch.setenv("LAND_DEADLINE", "5400")
    _, _, _, calls, _ = land_run([], _fakes())
    (cap,) = [c[1][3] for c in calls if c[0] == "land_wait"]
    assert cap is not None and 0 < cap <= 5400 - promotion.DEADLINE_RESERVE_S


def test_a_landers_window_grace_reaches_the_promotion_wait(land_run, monkeypatch):
    """`LAND_WINDOW_GRACE` is what the reboot window may add to the cap; unset is 0."""
    monkeypatch.setenv("LAND_WINDOW_GRACE", "22200")
    _, _, _, calls, _ = land_run([], _fakes())
    assert [c[1][4] for c in calls if c[0] == "land_wait"] == [22200]


def test_a_tag_no_k8s_entry_declares_is_flagged(land_run):
    """Nothing applies it, so the landing must not read the promotion as covering it."""
    fakes = Fakes(k8s_tags={MERGE_SHA: {"sonarr"}})
    rc, out, _, calls, logline = land_run(["--tags", "sonarr,typo"], fakes)
    assert rc == 1 and "VERDICT: deploy-failed" in out and "typo" in out
    assert "cause=tag-miss" in logline and "tags=typo" in logline
    assert not {"land_wait", "gate"} & set(_names(calls))


def test_an_empty_k8s_service_read_is_flagged(tmp_path):
    """A reader older than the merge commit's layout reads no service at all."""
    sha = commit(
        init_repo(tmp_path),
        "services",
        **{"k8s/services.yml": "containers_list: []\n"},
    )
    with pytest.raises(ValueError, match="older than that commit"):
        land_flux.k8s_tags_at(tmp_path, sha)


def test_a_non_empty_k8s_service_read_is_clean(tmp_path):
    sha = commit(
        init_repo(tmp_path),
        "services",
        **{"k8s/services.yml": "containers_list:\n  - name: registry\n"},
    )
    assert land_flux.k8s_tags_at(tmp_path, sha) == {"registry"}
