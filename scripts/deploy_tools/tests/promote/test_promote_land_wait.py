"""`promote.py land-wait`: wait until a promotion covers a merge commit, or a hold, or a timeout.

ADR-0020 records how `land.sh` waits on the cluster. `Sim`,
in `_land_wait_fakes.py`, answers every read `land_wait` makes. The deadline is tested in
test_promote_land_wait_deadline.py.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_promote_land_wait.py
"""

import io
import math
import os
import json
import tarfile
from dataclasses import replace

import pytest

from deploy_tools import forge
from deploy_tools.changed_set import UNCLASSIFIED, changed_set
from deploy_tools.promote_lib import wait as promote_wait
from deploy_tools.promote_lib import wait_reads
from deploy_tools import flux_host
from deploy_tools.flux_host import FluxHost
from _land_wait_fakes import D, M, P, Sim, at, digests, kustomization, soak_at
from _promote_fakes import FakeTransport, digest_of
from lib import kubectl as lib_kubectl
from lib import syslog_socket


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
    # fact: hosts/components/deploy-ui/CLAUDE.md#The page cancels, runs game actions and dismisses a row; the hold is cleared with `gh`, never from the page
    sim = Sim(polls=[at(P)], holds=[f"{P} failed=bento-pdf"])
    result = sim.wait()
    assert (result.verdict, result.cause) == ("deploy-failed", "promote-held")
    assert P in result.detail and "bento-pdf" in result.detail
    assert sim.sleeps == 0


def test_a_hold_set_during_the_wait_ends_it_as_deploy_failed():
    sim = Sim(polls=[at(P)], holds=["none", "none", "held by the operator"])
    result = sim.wait()
    assert result.cause == "promote-held" and sim.sleeps == 2


@pytest.mark.parametrize("suspended", [True, False])
def test_a_suspended_tag_ends_the_wait_at_once_where_unsuspended_it_gives_up(suspended):
    """The red half is the same fixture with the tag not suspended: nothing applies M, so the
    wait polls to `gave-up`."""
    entry = {"own": "own-b", "footprint": "b", "suspended": suspended}
    sim = Sim(
        polls=[at(P)], published={M: {"bento-pdf": entry}, P: digests(bento_pdf="a")}
    )
    result = sim.wait()
    if suspended:
        assert (result.verdict, result.cause) == ("suspended", "promote-suspended")
        assert "bento-pdf" in result.detail and sim.sleeps == 0
    else:
        assert result.verdict == "gave-up" and sim.sleeps > 0


def test_a_change_that_raced_the_gate_onto_a_suspended_tag_waits_for_the_hold():
    """M changes bento-pdf while it is suspended at M and at its ancestor, so `decide` holds
    and the wait ends `deploy-failed` there rather than `suspended` here."""
    before = {"own": "own-a", "footprint": "a", "suspended": True}
    after = {"own": "own-b", "footprint": "b", "suspended": True}
    sim = Sim(
        polls=[at(P)],
        holds=["none", f"{M} suspended-changed=bento-pdf"],
        published={M: {"bento-pdf": after}, P: {"bento-pdf": before}},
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
        polls=[at(P, "bento-pdf", "texbrain")],
        holds=[f"{P} failed=texbrain"],
        published={
            M: promote_wait.WaitReadError("sha-M holds no digests.json"),
            P: digests(bento_pdf="a", texbrain="t"),
        },
    )
    result = sim.wait(services=("bento-pdf",))
    assert result.cause == "promote-held" and result.widened
    assert "texbrain" in result.tags
    assert "None is this PR's (bento-pdf)" in result.detail
    assert (result.hold_sha, result.hold_owner) == (P, promote_wait.HOLD_OTHER)


@pytest.mark.parametrize(
    ("hold", "services", "owner"),
    [
        (f"{P} failed=texbrain,soak", ["bento-pdf"], promote_wait.HOLD_OTHER),
        (f"{P} failed=texbrain,bento-pdf", ["bento-pdf"], promote_wait.HOLD_OWN),
        (P, ["bento-pdf"], promote_wait.HOLD_UNATTRIBUTED),
        (f"{P} stateful=bento-pdf", ["bento-pdf"], promote_wait.HOLD_UNATTRIBUTED),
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
        published={M: {"bento-pdf": entry}, P: digests(bento_pdf="a")},
    )
    result = sim.wait()
    assert (result.verdict, result.cause) == ("deploy-failed", "promote-held")


def test_a_suspended_tag_beside_another_service_waits_on_the_other_alone():
    """bento-pdf never applies M, so the wait settles once texbrain and homelab do."""
    entry = {"own": "own-b", "footprint": "b", "suspended": True}
    sim = Sim(
        polls=[
            at(P),
            at(M, "texbrain") + [kustomization("bento-pdf", f"master@sha1:{P}")],
        ],
        published={
            M: {"bento-pdf": entry, **digests(texbrain="t2")},
            P: digests(bento_pdf="a", texbrain="t"),
        },
    )
    result = sim.wait(services=("bento-pdf", "texbrain"))
    assert result.verdict == "settled" and result.suspended == ("bento-pdf",)
    assert sim.sleeps == 1


def test_a_suspended_tag_outside_the_prs_services_does_not_end_the_wait():
    entry = {"own": "own-x", "footprint": "x", "suspended": True}
    sim = Sim(published={M: {"texbrain": entry}, P: {"texbrain": entry}})
    assert sim.wait(services=("bento-pdf",)).verdict == "settled"


_BEFORE = digests(sonarr="1", texbrain="1")
_AT_M = digests(sonarr="2", texbrain="2")
_WITHOUT_TEXBRAIN = digests(sonarr="2")


def _without_texbrain(applied: object, at_m: object = _AT_M) -> Sim:
    """M changes sonarr and texbrain; D, whose `digests.json` is `applied`, runs sonarr alone."""
    return Sim(polls=[at(D, "sonarr")], published={P: _BEFORE, M: at_m, D: applied})


def test_a_service_the_applied_bundle_no_longer_lists_is_not_waited_on():
    # fact: docs/deploy/landing/landing.md#Which landings wait on promotion
    sim = _without_texbrain(_WITHOUT_TEXBRAIN)
    result = sim.wait(services=("sonarr", "texbrain"))
    assert (result.verdict, result.revision, sim.sleeps) == ("settled", D, 0)
    assert (result.tags, result.moved) == (("sonarr",), ("sonarr",))
    assert "2 Kustomizations" in result.detail and "texbrain" in result.detail


def test_a_removed_service_is_not_waited_on_when_the_set_widened():
    unclassified = {**_AT_M, UNCLASSIFIED: {"own": "x", "footprint": "x"}}
    result = _without_texbrain(_WITHOUT_TEXBRAIN, at_m=unclassified).wait(services=())
    assert result.verdict == "settled" and result.widened
    assert result.tags == ("sonarr",)


def test_a_removed_service_waits_for_a_promotion_to_cover_the_merge():
    sim = _without_texbrain(_WITHOUT_TEXBRAIN)
    sim.polls = [at(P, "sonarr"), at(D, "sonarr")]
    assert (sim.wait(services=()).verdict, sim.sleeps) == ("settled", 1)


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


def test_no_promotion_within_the_timeout_gives_up():
    sim = Sim(polls=[at(P)])
    result = sim.wait()
    assert (result.verdict, result.cause) == ("gave-up", "promote-timeout")
    assert sim.sleeps == math.ceil(
        promote_wait.LAND_WAIT_TIMEOUT_S / promote_wait.POLL_S
    )
    assert "publish" in result.detail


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


# M changes bento-pdf, so its changed set holds `soak` as C2 puts it beside any tag.
SOAK_PUBLISHED = {
    M: digests(bento_pdf="b", soak="k"),
    P: digests(bento_pdf="a", soak="k"),
}
for _found in SOAK_PUBLISHED.values():
    _found["bento-pdf"]["suspended"] = False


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
    polls = [[*at(M, "bento-pdf"), SOAK_FAILED]]
    return Sim(polls=polls, published=SOAK_PUBLISHED, **kw)


def test_the_fixture_changed_set_holds_soak():
    """Without this every case below would settle on a set the soak never joined."""
    found = changed_set(SOAK_PUBLISHED[M], SOAK_PUBLISHED[P], {"soak": []})
    assert "soak" in found.names


def test_every_tag_ready_and_no_flux_soak_status_keeps_waiting():
    """The red half against a wait that reads only the tags: it would settle at the first poll."""
    sim = _soak_sim()
    result = sim.wait()
    assert result.verdict == "gave-up" and sim.annotations == []
    assert sim.soak_reads and set(sim.soak_reads) == {M}


def test_a_pending_flux_soak_keeps_waiting():
    sim = _soak_sim(soak={M: ["pending"]})
    assert sim.wait().verdict == "gave-up"


def test_a_flux_soak_success_on_r_settles():
    sim = _soak_sim(soak={M: [None, "pending", "success"]})
    result = sim.wait()
    assert (result.verdict, result.revision) == ("settled", M)
    assert sim.sleeps == 2 and len(sim.annotations) == 1


@pytest.mark.parametrize("state", ["failure", "error"])
def test_a_flux_soak_failure_on_r_ends_as_soak_failed_before_any_hold(state):
    sim = _soak_sim(soak={M: [state]})
    result = sim.wait()
    assert (result.verdict, result.cause) == ("deploy-failed", "soak-failed")
    assert "app=soak" in result.detail and "terminated.message" in result.detail
    assert sim.sleeps == 0 and sim.annotations == []


@pytest.mark.parametrize("cut", SOAK_CUT_SHORT.values(), ids=SOAK_CUT_SHORT)
def test_a_soak_cut_short_by_a_controller_restart_settles_when_its_job_completes(cut):
    sim = _soak_sim(soak={M: ["failure", "failure", "success"]})
    sim.polls = [[*at(M, "bento-pdf"), cut]]
    result = sim.wait()
    assert (result.verdict, result.revision) == ("settled", M)
    assert sim.sleeps == 2


def test_a_soak_cut_short_whose_job_then_fails_ends_as_soak_failed():
    sim = _soak_sim(soak={M: ["failure"]})
    cut = [*at(M, "bento-pdf"), SOAK_CUT_SHORT["written"]]
    # Each poll reads the Kustomizations twice: once to wait on, once to confirm the failure.
    sim.polls = [cut, cut, [*at(M, "bento-pdf"), SOAK_FAILED]]
    result = sim.wait()
    assert (result.verdict, result.cause) == ("deploy-failed", "soak-failed")
    assert sim.sleeps == 1


def test_a_soak_failure_the_cluster_cannot_confirm_keeps_waiting():
    sim = _soak_sim(soak={M: ["failure", "success"]})
    applied = at(M, "bento-pdf")
    sim.polls = [applied, promote_wait.WaitReadError("connection refused"), applied]
    result = sim.wait()
    assert result.verdict == "settled" and sim.sleeps == 1


def test_a_flux_soak_success_on_another_commit_keeps_waiting():
    """D covers M only once Flux applies D; M's success says nothing about R = D."""
    sim = _soak_sim(soak={M: ["success"]})
    sim.polls = [at(D, "bento-pdf")]
    assert sim.wait().verdict == "gave-up"
    assert set(sim.soak_reads) == {D}


def test_an_unreadable_flux_soak_is_no_verdict_and_the_next_success_settles():
    sim = _soak_sim(soak={M: [forge.ForgeError("HTTP 502"), "success"]})
    result = sim.wait()
    assert result.verdict == "settled" and sim.sleeps == 1


def _changed_set_sim(**kwargs: object) -> Sim:
    """bento-pdf's footprint moved between P and M; sonarr's did not and is not Ready."""
    polls = [[*at(M, "bento-pdf"), kustomization("sonarr", f"master@sha1:{P}", False)]]
    published = {
        M: digests(bento_pdf="b", sonarr="s", _unclassified="u"),
        P: digests(bento_pdf="a", sonarr="s", _unclassified="u"),
    }
    return replace(Sim(polls=polls, published=published), **kwargs)


def test_an_unchanged_tag_that_is_not_ready_does_not_block_settled():
    result = _changed_set_sim().wait()
    assert result.verdict == "settled" and not result.widened


def test_a_changed_tag_that_is_not_ready_blocks_settled():
    sim = _changed_set_sim(
        polls=[[*at(M), kustomization("bento-pdf", f"master@sha1:{M}", False)]]
    )
    assert sim.wait().verdict == "gave-up"


def test_a_soak_kustomization_not_ready_is_never_waited_on_its_status_decides():
    """`soak` reads Ready only after its Job judged, so the wait reads `flux/soak` instead."""
    polls = [[*at(M, "bento-pdf"), kustomization("soak", f"master@sha1:{M}", False)]]
    sim = Sim(polls=polls, published=SOAK_PUBLISHED, soak={M: ["success"]})
    assert sim.wait().verdict == "settled"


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


def test_an_origin_revision_descending_from_the_merge_settles():
    assert Sim(polls=[at(D)]).wait().revision == D


def test_an_absent_origin_revision_keeps_waiting():
    assert Sim(polls=[[kustomization("homelab")]]).wait().verdict == "gave-up"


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


def test_settled_writes_one_promote_annotation_naming_the_published_tags():
    sim = Sim(polls=[at(D)])
    sim.wait(services=("bento-pdf", "it-tools"))
    assert sim.annotations == [
        f"event=deploy services=bento-pdf,it-tools sha={D[:8]} result=ok source=promote"
    ]


@pytest.mark.parametrize(
    "sim",
    [Sim(polls=[at(P)], holds=[f"{P} failed=bento-pdf"]), Sim(polls=[at(P)])],
    ids=["deploy-failed", "gave-up"],
)
def test_deploy_failed_and_gave_up_write_no_annotation(sim):
    assert sim.wait().verdict != "settled"
    assert sim.annotations == []


def test_the_exit_codes_are_land_sh_s(capsys):
    assert (
        promote_wait.report_wait(
            M, promote_wait.WaitResult(promote_wait.WaitVerdict.SETTLED, revision=D)
        )
        == 0
    )
    assert (
        promote_wait.report_wait(
            M, promote_wait.WaitResult(promote_wait.WaitVerdict.DEPLOY_FAILED)
        )
        == 1
    )
    assert (
        promote_wait.report_wait(
            M, promote_wait.WaitResult(promote_wait.WaitVerdict.GAVE_UP)
        )
        == 75
    )
    assert capsys.readouterr().out.splitlines()[-1].startswith("verdict=gave-up ")


def test_a_verdict_outside_the_set_is_refused_where_the_result_is_built():
    """A misspelt verdict would otherwise reach `wait_on_promotion` and end the wrong way."""
    with pytest.raises(ValueError, match="setled"):
        promote_wait.WaitResult("setled")  # pyright: ignore[reportArgumentType]


def _bundle(files: dict[str, bytes]) -> bytes:
    """A gzipped tarball shaped as `flux push artifact` writes one, paths under `./`."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, body in files.items():
            info = tarfile.TarInfo(f"./{name}")
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
    return out.getvalue()


class BlobTransport(FakeTransport):
    """`FakeTransport` plus one layer blob, served at its digest."""

    def __init__(self, layer: bytes):
        super().__init__()
        self.layer = layer
        self.layer_digest = digest_of("layer")
        self.tags[f"sha-{M}"] = digest_of(M)
        self.manifests[f"sha-{M}"] = {"layers": [{"digest": self.layer_digest}]}

    def __call__(self, method, url, headers):
        if url.endswith(f"/blobs/{self.layer_digest}"):
            self.requests.append((method, url))
            return forge.Response(200, body=self.layer)
        return super().__call__(method, url, headers)


def test_the_digests_file_is_read_out_of_the_bundle_layer():
    body = json.dumps(digests(bento_pdf="b")).encode()
    transport = BlobTransport(
        _bundle({"flux/kustomization.yaml": b"", "digests.json": body})
    )
    registry = forge.Registry(transport, None)
    files = registry.bundle(f"sha-{M}")
    assert files is not None and files["digests.json"] == body
    assert registry.bundle(f"sha-{P}") is None


def test_a_bundle_without_the_digests_file_is_a_read_error():
    transport = BlobTransport(_bundle({"flux/kustomization.yaml": b""}))
    f = forge.Forge(
        forge.Registry(transport, None),
        forge.GitHub(transport, lambda: None),
        forge.Cosign(),
    )
    with pytest.raises(promote_wait.WaitReadError, match=r"holds no digests\.json"):
        wait_reads._bundle_digests(f, M)


def test_the_kustomization_list_is_read_with_the_read_only_kubectl():
    import subprocess

    seen = []

    def kubectl(cluster, *args, timeout):
        seen.append((cluster, args))
        return subprocess.CompletedProcess(args, 0, json.dumps({"items": at(M)}), "")

    assert FluxHost(kubectl=kubectl).kustomizations() == at(M)
    assert seen == [
        (
            "prod",
            (
                "get",
                "kustomizations.kustomize.toolkit.fluxcd.io",
                "-n",
                "flux-system",
                "-o",
                "json",
            ),
        )
    ]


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


def test_the_deploy_annotation_is_sent_from_this_process_under_its_tag(syslog_received):
    """A `logger` child can lose `_SYSTEMD_UNIT`; a datagram from land-wait itself keeps it."""
    FluxHost().log(promote_wait.ANNOTATION_TAG, "event=deploy source=promote")
    assert (
        syslog_received()
        == f"<13>deploy-annotation[{os.getpid()}]: event=deploy source=promote"
    )


def test_a_refused_deploy_annotation_is_ignored():
    """`_no_syslog` aims the send at a path nothing is bound to, so the socket refuses it."""
    with pytest.raises(FileNotFoundError):
        syslog_socket.send(promote_wait.ANNOTATION_TAG, "event=deploy source=promote")
    FluxHost().log(promote_wait.ANNOTATION_TAG, "event=deploy source=promote")
