"""`land_wait`: wait until a promotion covers a merge commit, or a hold, or a timeout.

ADR-0020 records how `land.sh` waits on the cluster. `Sim`,
in `_land_wait_fakes.py`, answers every read `land_wait` makes. The deadline is tested in
test_promote_land_wait_deadline.py.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_promote_land_wait.py
"""

import json
import subprocess
from dataclasses import replace

import pytest

from deploy_tools import forge
from deploy_tools.promote_lib import wait as promote_wait
from deploy_tools import flux_host
from deploy_tools.flux_host import FluxHost
from _land_wait_fakes import D, M, P, Sim, at, digests, kustomization, soak_at
from _promote_fakes import World, digest_of
from lib import kubectl as lib_kubectl


def test_a_promotion_at_the_merge_commit_settles():
    result = Sim().wait()
    assert result.verdict == "settled" and result.revision == M


def test_an_evicted_run_whose_descendant_settles_settles():
    """M's own run was evicted, so no promotion ever applied M itself; D's covers it."""
    sim = Sim(polls=[at(P), at(P), at(D)])
    result = sim.wait()
    assert result.verdict == "settled" and result.revision == D
    assert sim.sleeps == 2


def test_a_hold_set_before_the_merge_ends_the_wait_at_the_first_poll():
    sim = Sim(polls=[at(P)], holds=[f"{P} failed=headlamp"])
    result = sim.wait()
    assert (result.verdict, result.cause) == ("deploy-failed", "promote-held")
    assert P in result.detail and "headlamp" in result.detail
    assert sim.sleeps == 0


@pytest.mark.parametrize(
    ("published", "ended"),
    [
        ({M: digests(headlamp="a"), P: digests(headlamp="a")}, ("unchanged", ())),
        (
            {M: digests(headlamp="b"), P: digests(headlamp="a")},
            ("deploy-failed", ("headlamp",)),
        ),
    ],
    ids=["no-service-changed", "a-service-changed"],
)
def test_a_hold_is_judged_by_what_the_merge_changed_once_its_bundle_is_out(
    published, ended
):
    sim = Sim(
        polls=[at(P, "headlamp", "texbrain")],
        holds=[f"{P} failed=texbrain"],
        published=published,
        published_from_poll=2,
    )
    result = sim.wait(services=())
    assert (result.verdict, result.tags) == ended
    assert sim.sleeps == 2


def test_a_hold_whose_merge_never_publishes_ends_deploy_failed():
    sim = Sim(polls=[at(P, "texbrain")], holds=[f"{P} failed=texbrain"])
    result = sim.wait(services=())
    assert (result.verdict, result.cause) == ("deploy-failed", "promote-held")
    assert sum(sim.slept) == promote_wait.HOLD_PUBLISH_WAIT_S


@pytest.mark.parametrize("suspended", [True, False])
def test_a_suspended_tag_ends_the_wait_at_once_where_unsuspended_it_gives_up(suspended):
    """The red half is the same fixture with the tag not suspended: nothing applies M, so the
    wait polls to `gave-up`."""
    entry = {"own": "own-b", "footprint": "b", "suspended": suspended}
    sim = Sim(
        polls=[at(P)], published={M: {"headlamp": entry}, P: digests(headlamp="a")}
    )
    result = sim.wait()
    if suspended:
        assert (result.verdict, result.cause) == ("suspended", "promote-suspended")
        assert "headlamp" in result.detail and sim.sleeps == 0
    else:
        assert result.verdict == "gave-up" and sim.sleeps > 0


def test_a_change_that_raced_the_gate_onto_a_suspended_tag_waits_for_the_hold():
    """M changes headlamp while it is suspended at M and at its ancestor, so `decide` holds
    and the wait ends `deploy-failed` there rather than `suspended` here."""
    before = {"own": "own-a", "footprint": "a", "suspended": True}
    after = {"own": "own-b", "footprint": "b", "suspended": True}
    sim = Sim(
        polls=[at(P)],
        holds=["none", f"{M} suspended-changed=headlamp"],
        published={M: {"headlamp": after}, P: {"headlamp": before}},
    )
    result = sim.wait()
    assert (result.verdict, result.cause) == ("deploy-failed", "promote-held")
    assert sim.sleeps == 1


def test_an_unread_hold_does_not_end_a_suspended_wait():
    before = {"own": "own-a", "footprint": "a"}
    after = {"own": "own-b", "footprint": "b", "suspended": True}
    sim = Sim(
        polls=[at(P)],
        holds=[forge.ForgeError("HTTP 502"), f"{P} failed=texbrain"],
        published={M: {"headlamp": after}, P: {"headlamp": before}},
    )
    result = sim.wait()
    assert (result.verdict, result.cause) == ("deploy-failed", "promote-held")
    assert sim.sleeps == 1


def test_a_settled_wait_tells_a_moved_tag_from_its_dependent():
    applied = [
        *at(M, "traefik"),
        kustomization("sonarr", f"master@sha1:{M}", depends_on=("traefik",)),
    ]
    old, new = digests(traefik="1", sonarr="s"), digests(traefik="2", sonarr="s")
    result = Sim(polls=[applied], published={M: new, P: old}).wait(services=())
    assert result.verdict == "settled"
    assert (result.tags, result.moved) == (("sonarr", "traefik"), ("traefik",))


def test_a_settled_wait_on_a_widened_set_says_no_tag_moved():
    vanished = {M: digests(traefik="2")}
    result = Sim(polls=[at(M, "traefik")], published=vanished).wait(services=())
    assert result.verdict == "settled" and result.widened
    assert (result.tags, result.moved) == (("traefik",), ())


def test_a_widened_set_attributes_a_hold_by_the_prs_services_alone():
    """On a widened set: every listed name joins the tags, so it is no evidence."""
    sim = Sim(
        polls=[at(P, "headlamp", "texbrain")],
        holds=[f"{P} failed=texbrain"],
        published={
            M: promote_wait.WaitReadError("sha-M holds no digests.json"),
            P: digests(headlamp="a", texbrain="t"),
        },
    )
    result = sim.wait(services=("headlamp",))
    assert result.cause == "promote-held" and result.widened
    assert "texbrain" in result.tags
    assert "None is this PR's (headlamp)" in result.detail
    assert (result.hold_sha, result.hold_owner) == (P, promote_wait.HOLD_OTHER)


@pytest.mark.parametrize(
    ("hold", "services", "owner"),
    [
        (f"{P} failed=texbrain,soak", ["headlamp"], promote_wait.HOLD_OTHER),
        (f"{P} failed=texbrain,headlamp", ["headlamp"], promote_wait.HOLD_OWN),
        (f"{P} failed=headlamp-deferred", ["headlamp"], promote_wait.HOLD_OWN),
        (P, ["headlamp"], promote_wait.HOLD_UNATTRIBUTED),
        (f"{P} stateful=headlamp", ["headlamp"], promote_wait.HOLD_UNATTRIBUTED),
        (f"{P} failed=texbrain", [], promote_wait.HOLD_UNATTRIBUTED),
    ],
)
def test_a_hold_is_owned_by_the_pr_whose_services_it_names(hold, services, owner):
    """Only a `failed=` hold names services, and a PR with none can match no name."""
    assert promote_wait.hold_owner(hold, services) == owner


def test_a_hold_beside_a_suspended_tag_ends_the_wait_deploy_failed():
    entry = {"own": "own-b", "footprint": "b", "suspended": True}
    sim = Sim(
        polls=[at(P)],
        holds=[f"{P} failed=texbrain"],
        published={M: {"headlamp": entry}, P: digests(headlamp="a")},
    )
    result = sim.wait()
    assert (result.verdict, result.cause) == ("deploy-failed", "promote-held")


def test_a_suspended_tag_beside_another_service_waits_on_the_other_alone():
    """headlamp never applies M, so the wait settles once texbrain and homelab do."""
    entry = {"own": "own-b", "footprint": "b", "suspended": True}
    sim = Sim(
        polls=[
            at(P),
            at(M, "texbrain") + [kustomization("headlamp", f"master@sha1:{P}")],
        ],
        published={
            M: {"headlamp": entry, **digests(texbrain="t2")},
            P: digests(headlamp="a", texbrain="t"),
        },
    )
    result = sim.wait(services=("headlamp", "texbrain"))
    assert result.verdict == "settled" and result.suspended == ("headlamp",)
    assert sim.sleeps == 1


_BEFORE = digests(sonarr="1", texbrain="1")
_AT_M = digests(sonarr="2", texbrain="2")
_WITHOUT_TEXBRAIN = digests(sonarr="2")


def _without_texbrain(applied: object, at_m: object = _AT_M) -> Sim:
    """M changes sonarr and texbrain; D, whose `digests.json` is `applied`, runs sonarr alone."""
    return Sim(polls=[at(D, "sonarr")], published={P: _BEFORE, M: at_m, D: applied})


def test_a_service_the_applied_bundle_no_longer_lists_is_not_waited_on():
    sim = _without_texbrain(_WITHOUT_TEXBRAIN)
    result = sim.wait(services=("sonarr", "texbrain"))
    assert (result.verdict, result.revision, sim.sleeps) == ("settled", D, 0)
    assert (result.tags, result.moved) == (("sonarr",), ("sonarr",))
    assert "2 Kustomizations" in result.detail and "texbrain" in result.detail


@pytest.mark.parametrize(
    "applied",
    [
        _AT_M,
        None,
        forge.ForgeError("ghcr timed out"),
        {"sonarr": "not an object"},
    ],
    ids=["listed", "unpublished", "unreadable", "malformed"],
)
def test_an_absent_service_stays_pending_unless_the_applied_bundle_omits_it(applied):
    result = _without_texbrain(applied).wait(services=())
    assert (result.verdict, result.cause) == ("gave-up", "promote-timeout")
    assert result.tags == ("sonarr", "texbrain")


def test_an_unreadable_hold_keeps_the_wait_going():
    sim = Sim(polls=[at(P), at(M)], holds=[forge.ForgeError("gh timed out"), "none"])
    assert sim.wait().verdict == "settled"


def test_an_unreadable_kustomization_list_never_reads_as_settled():
    sim = Sim(polls=[forge.ForgeError("kubectl exited 1")])
    assert sim.wait().verdict == "gave-up"


def test_a_host_with_no_readable_kubeconfig_gives_up_at_the_first_poll():
    """Four landings held every slot for an hour retrying a read no retry fixes."""
    error = flux_host.KubectlSetupError("no readable kubeconfig (tried $KUBECONFIG)")
    sim = Sim(polls=[error, at(M)])
    result = sim.wait()
    assert (result.verdict, result.cause) == ("gave-up", "gate-unreadable")
    assert sim.sleeps == 0
    assert "no readable kubeconfig" in result.detail


# M changes headlamp, so its changed set holds `soak` as C2 puts it beside any tag.
SOAK_PUBLISHED = {
    M: digests(headlamp="b", soak="k"),
    P: digests(headlamp="a", soak="k"),
}
for _found in SOAK_PUBLISHED.values():
    _found["headlamp"]["suspended"] = False


SOAK_FAILED = soak_at(
    M, "False", "HealthCheckFailed", "failed early due to stalled resources"
)
# The `soak` Kustomization once the kustomize-controller waiting on its Job is replaced. The
# controller's last status write goes through in the first and is cancelled in the second.
SOAK_CUT_SHORT = {
    "written": soak_at(M, "False", "HealthCheckFailed", "context canceled"),
    "unwritten": soak_at(M, "Unknown", "Progressing", "Reconciliation in progress"),
}


def _soak_sim(**kw) -> Sim:
    polls = [[*at(M, "headlamp"), SOAK_FAILED]]
    return Sim(polls=polls, published=SOAK_PUBLISHED, **kw)


def test_a_flux_soak_success_on_r_settles():
    sim = _soak_sim(soak={M: [None, "pending", "success"]})
    result = sim.wait()
    assert (result.verdict, result.revision) == ("settled", M)
    assert sim.sleeps == 2


def test_once_only_the_soak_is_missing_the_wait_polls_every_10s_for_5_minutes():
    sim = _soak_sim(soak={M: ["pending"] * 32 + ["success"]})
    assert sim.wait().verdict == "settled"
    assert sim.slept == [10] * 30 + [30] * 2


@pytest.mark.parametrize("state", ["failure", "error"])
def test_a_flux_soak_failure_on_r_ends_as_soak_failed_before_any_hold(state):
    sim = _soak_sim(soak={M: [state]})
    result = sim.wait()
    assert (result.verdict, result.cause) == ("deploy-failed", "soak-failed")
    assert "app=soak" in result.detail and "terminated.message" in result.detail
    assert sim.sleeps == 0


@pytest.mark.parametrize("cut", SOAK_CUT_SHORT.values(), ids=SOAK_CUT_SHORT)
def test_a_soak_cut_short_by_a_controller_restart_settles_when_its_job_completes(cut):
    sim = _soak_sim(soak={M: ["failure", "failure", "success"]})
    sim.polls = [[*at(M, "headlamp"), cut]]
    result = sim.wait()
    assert (result.verdict, result.revision) == ("settled", M)
    assert sim.sleeps == 2


def test_a_soak_failure_the_cluster_cannot_confirm_keeps_waiting():
    sim = _soak_sim(soak={M: ["failure", "success"]})
    applied = at(M, "headlamp")
    sim.polls = [applied, promote_wait.WaitReadError("connection refused"), applied]
    result = sim.wait()
    assert result.verdict == "settled" and sim.sleeps == 1


def test_a_flux_soak_success_on_another_commit_keeps_waiting():
    """D covers M only once Flux applies D; M's success says nothing about R = D."""
    sim = _soak_sim(soak={M: ["success"]})
    sim.polls = [at(D, "headlamp")]
    assert sim.wait().verdict == "gave-up"
    assert set(sim.soak_reads) == {D}


def test_an_unreadable_flux_soak_is_no_verdict_and_the_next_success_settles():
    sim = _soak_sim(soak={M: [forge.ForgeError("HTTP 502"), "success"]})
    result = sim.wait()
    assert result.verdict == "settled" and sim.sleeps == 1


def _changed_set_sim(**kwargs: object) -> Sim:
    """headlamp's footprint moved between P and M; sonarr's did not and is not Ready."""
    polls = [[*at(M, "headlamp"), kustomization("sonarr", f"master@sha1:{P}", False)]]
    published = {
        M: digests(headlamp="b", sonarr="s", _unclassified="u"),
        P: digests(headlamp="a", sonarr="s", _unclassified="u"),
    }
    return replace(Sim(polls=polls, published=published), **kwargs)


def test_an_unchanged_tag_that_is_not_ready_does_not_block_settled():
    result = _changed_set_sim().wait()
    assert result.verdict == "settled" and not result.widened


def _broken_dependent_sim(last_good: str) -> Sim:
    """headlamp moved and applied M; sonarr, which depends on it, is not Ready at M."""
    sonarr = kustomization("sonarr", f"master@sha1:{M}", False)
    sonarr["spec"] = {**sonarr.get("spec", {}), "dependsOn": [{"name": "headlamp"}]}
    return _changed_set_sim(polls=[[*at(M, "headlamp"), sonarr]], last_good=last_good)


def test_a_dependent_broken_before_the_merge_does_not_block_settled():
    result = _broken_dependent_sim(last_good=M).wait()
    assert result.verdict == "settled"
    assert "sonarr was broken before this merge" in result.detail


def test_a_dependent_blocks_settled_until_verify_has_passed_the_merge():
    assert _broken_dependent_sim(last_good=P).wait().verdict == "gave-up"


@pytest.mark.parametrize(
    ("applied", "ready"), [(M, False), (P, True)], ids=["not-ready", "before-the-merge"]
)
def test_a_changed_tag_not_yet_ready_at_the_merge_blocks_settled(applied, ready):
    headlamp = kustomization("headlamp", f"master@sha1:{applied}", ready)
    assert _changed_set_sim(polls=[[*at(M), headlamp]]).wait().verdict == "gave-up"


def test_an_ancestor_with_no_digests_json_waits_on_every_name():
    sim = _changed_set_sim()
    sim.published[P] = promote_wait.WaitReadError("sha-P holds no digests.json")
    result = sim.wait()
    assert result.verdict == "gave-up"
    assert "the ancestor's digests.json" in result.widened


def test_a_merge_not_yet_published_waits_on_every_name_until_it_is():
    """Publish follows CI, so `sha-<M>` is usually absent when the wait starts."""
    sim = _changed_set_sim(published_from_poll=2)
    result = sim.wait()
    assert result.verdict == "settled" and not result.widened
    assert sim.sleeps == 2


def test_a_last_applied_revision_without_an_origin_revision_keeps_waiting():
    digest = "prod@sha256:" + "0" * 64
    polls = [[kustomization("homelab", applied=digest)]]
    assert Sim(polls=polls).wait().verdict == "gave-up"


def test_an_origin_revision_the_checkout_has_not_fetched_keeps_waiting():
    assert Sim(polls=[at(D)], unfetched={D}).wait().verdict == "gave-up"


@pytest.mark.parametrize(
    "revision",
    [None, "master@sha1:abc", "prod@sha256:" + "0" * 64, "main@sha1:" + "a" * 40],
)
def test_only_a_master_sha1_origin_revision_names_a_commit(revision):
    assert promote_wait.origin_commit(kustomization("homelab", revision)) is None


def test_settled_returns_the_tags_the_landing_named():
    sim = Sim(polls=[at(D)])
    result = sim.wait(services=("headlamp", "it-tools"))
    assert result.tags == ("headlamp", "it-tools")


def test_the_digests_file_is_read_out_of_the_bundle_layer(tmp_path):
    world = World(tmp_path, size=1)
    body = json.dumps(digests(headlamp="b")).encode()
    # `flux push artifact` writes its paths under `./`.
    world.publish(M, files={"./flux/kustomization.yaml": b"", "./digests.json": body})
    world.transport.manifests[f"sha-{M}"] = world.transport.manifests[digest_of(M)]
    registry = world.clients().registry
    files = registry.bundle(f"sha-{M}")
    assert files is not None and files["digests.json"] == body
    assert registry.bundle(f"sha-{P}") is None


def test_the_kustomization_list_is_read_from_the_production_cluster():
    clusters = []

    def kubectl(cluster, *args, timeout):
        clusters.append(cluster)
        return subprocess.CompletedProcess(args, 0, json.dumps({"items": at(M)}), "")

    assert FluxHost(kubectl=kubectl).kustomizations() == at(M)
    assert clusters == ["prod"]


def test_a_missing_kubeconfig_is_a_setup_error_and_a_wrong_cluster_is_not():
    def missing(cluster, *args, timeout):
        raise lib_kubectl.MissingKubectl("no readable kubeconfig")

    def wrong(cluster, *args, timeout):
        raise lib_kubectl.WrongCluster("staging")

    with pytest.raises(flux_host.KubectlSetupError, match="no readable kubeconfig"):
        FluxHost(kubectl=missing).kustomizations()
    with pytest.raises(forge.ForgeError) as exc:
        FluxHost(kubectl=wrong).kustomizations()
    assert not isinstance(exc.value, flux_host.KubectlSetupError)
