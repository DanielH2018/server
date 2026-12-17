"""Every landing reaches land-wait, and the changed set names the tags it gates (D6.12).

Each PR here must reach `promote.py land-wait`, and the tags its `source=promote` annotation
and its health gate name come from the two `digests.json` files, not from the PR's paths.

Every boundary is a `_land_fakes.py` fake except land-wait, which is the real
`promote_wait.land_wait` over `_land_wait_fakes.Sim`. The classifier answers what the real
`land_tags` answers for each PR's paths, so the tree under test decides whether a PR reaches
the wait. ADR-0020 records the wait and its changed set.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_waits_on_the_changed_set.py
"""

import json
from dataclasses import replace

import pytest

from _land_fakes import MERGE_SHA, PRIMARY, Fakes, build_classifier, build_tools
from _land_wait_fakes import M, P, Sim, at, digests
from deploy_tools.land_lib import land_tags
from deploy_tools.promote_lib import wait as promote_wait

FLUX = ("authelia", "bento-pdf", "texbrain")


@pytest.fixture
def land_run_main(monkeypatch, capsys):
    """`land.main(["--pr", "999"])` over the given tools and classifier; (rc, stdout)."""
    from deploy_tools import land

    def run(tools, classifier, *args):
        monkeypatch.setenv("LAND_PRIMARY", str(PRIMARY))
        rc = land.main(["--pr", "999", *args], tools=tools, classifier=classifier)
        return rc, capsys.readouterr().out

    return run


def _land(land_run_main, paths: list[str], sim: Sim, changed_files=None, **kwargs):
    """Land a PR changing `paths`, with land-wait reading `sim`; (rc, out, calls).

    The landing's merge commit is `MERGE_SHA`; the simulated registry names it `M`.
    `changed_files` above `len(paths)` is a list `gh` truncated, so the landing needs `--since`.
    `kwargs` are further `Fakes` fields.
    """
    changed_files = len(paths) if changed_files is None else changed_files
    fakes = Fakes(
        gh_views={
            "files,changedFiles": {
                "files": [{"path": p} for p in paths],
                "changedFiles": changed_files,
            }
        },
        derived=land_tags.derive(paths, changed_files),
        plane=land_tags.plane_note(paths),
        k8s_tags={MERGE_SHA: set(FLUX) | {"sonarr", "radarr"}},
        gate=(True, []),
        **kwargs,
    )
    tools, calls = build_tools(fakes)

    def land_wait(
        sha, services, primary, cap_s, window_grace_s, on_root_alone, on_ready
    ):
        calls.append(("land_wait", (sha, services), {}))
        return promote_wait.land_wait(
            sim.reads(),
            M,
            services,
            cap_s=cap_s,
            window_grace_s=window_grace_s,
            on_root_alone=on_root_alone,
            on_ready=on_ready,
        )

    tools = replace(tools, flux=replace(tools.flux, land_wait=land_wait))
    since = ("--since", "beefbeef") if changed_files > len(paths) else ()
    rc, out = land_run_main(tools, build_classifier(fakes, calls), *since)
    return rc, out, calls


def _gated(calls) -> list:
    return [c[1][0] for c in calls if c[0] == "gate"]


def _annotation(tags: str) -> list[str]:
    return [f"event=deploy services={tags} sha={M[:8]} result=ok source=promote"]


def test_a_pr_that_moves_no_bundle_tag_waits_on_homelab_and_writes_no_annotation(
    land_run_main,
):
    """The empty changed set: a deploy annotation would name no service."""
    same = digests(authelia="a", bento_pdf="b", texbrain="t")
    sim = Sim(polls=[at(M)], published={M: same, P: same})
    rc, out, calls = _land(land_run_main, ["scripts/dev/fanout.py"], sim)
    assert "VERDICT: nothing-to-deploy" in out, out
    assert rc == 0
    assert [c[1] for c in calls if c[0] == "land_wait"] == [(MERGE_SHA, [])]
    assert sim.annotations == []
    assert _gated(calls) == []


SERVICE_MANIFEST = "k8s/roles/bento-pdf/builder.py"


def test_a_service_manifest_pr_reaches_land_wait_and_settles_on_its_verdict(
    land_run_main,
):
    sim = Sim(
        polls=[at(M, "bento-pdf")],
        published={
            M: digests(authelia="a", bento_pdf="b2", texbrain="t"),
            P: digests(authelia="a", bento_pdf="b1", texbrain="t"),
        },
    )
    rc, out, calls = _land(land_run_main, [SERVICE_MANIFEST], sim)
    assert "VERDICT: settled" in out, out
    assert rc == 0
    assert [c[1] for c in calls if c[0] == "land_wait"] == [(MERGE_SHA, [])]
    assert sim.annotations == _annotation("bento-pdf")
    assert _gated(calls) == [["bento-pdf"]]


def test_the_promotion_wait_counts_the_kustomizations_ready_in_the_state_record(
    land_run_main,
):
    sim = Sim(
        polls=[at(P, "bento-pdf"), at(M, "bento-pdf")],
        published={
            M: digests(authelia="a", bento_pdf="b2", texbrain="t"),
            P: digests(authelia="a", bento_pdf="b1", texbrain="t"),
        },
    )
    rc, out, calls = _land(land_run_main, [SERVICE_MANIFEST], sim)
    assert rc == 0, out
    records = [json.loads(c[1][1]) for c in calls if c[0] == "record"]
    # `homelab` and `bento-pdf`, applied at P on the first poll and at M on the second.
    assert [r["progress"] for r in records if r["state"] == "promoting"] == [
        None,
        {"done": 0, "total": 2, "what": "Kustomizations ready"},
        {"done": 2, "total": 2, "what": "Kustomizations ready"},
    ]


def test_a_service_manifest_pr_ends_on_land_waits_failed_verdict(land_run_main):
    """A promotion hold naming the service ends the landing, and no health gate runs."""
    sim = Sim(
        polls=[at(P)],
        holds=[f"{P} failed=bento-pdf"],
        published={
            M: digests(authelia="a", bento_pdf="b2", texbrain="t"),
            P: digests(authelia="a", bento_pdf="b1", texbrain="t"),
        },
    )
    rc, out, calls = _land(land_run_main, [SERVICE_MANIFEST], sim)
    assert "VERDICT: deploy-failed" in out, out
    assert rc == 1
    assert [c[1] for c in calls if c[0] == "land_wait"] == [(MERGE_SHA, [])]
    assert _gated(calls) == []


def test_a_shared_builder_pr_reaches_land_wait_and_gates_the_changed_set(
    land_run_main,
):
    """A shared builder module moves bento-pdf and authelia, and no path names either."""
    sim = Sim(
        polls=[at(M, "authelia", "bento-pdf")],
        published={
            M: digests(authelia="a2", bento_pdf="b2", texbrain="t"),
            P: digests(authelia="a1", bento_pdf="b1", texbrain="t"),
        },
    )
    rc, out, calls = _land(
        land_run_main, ["scripts/renderer/builders/workload.py"], sim
    )
    assert "VERDICT: settled" in out, out
    assert rc == 0
    assert [c[1] for c in calls if c[0] == "land_wait"] == [(MERGE_SHA, [])]
    assert sim.annotations == _annotation("authelia,bento-pdf")
    assert _gated(calls) == [["authelia", "bento-pdf"]]


def test_a_range_over_the_file_page_with_a_builder_module_settles_on_the_changed_set(
    land_run_main,
):
    """`gh` lists 100 of 137 files, and the diff since `--since` derives no tag for its
    builder module, so the verdict rests on land-wait alone."""
    sim = Sim(
        polls=[at(M, "bento-pdf")],
        published={
            M: digests(authelia="a", bento_pdf="b2", texbrain="t"),
            P: digests(authelia="a", bento_pdf="b1", texbrain="t"),
        },
    )
    rc, out, calls = _land(
        land_run_main,
        ["scripts/renderer/builders/role.py"],
        sim,
        changed_files=137,
    )
    assert "VERDICT: settled" in out, out
    assert "needs-manual-apply" not in out and "target=daniel-pi" not in out
    assert rc == 0
    assert [c[1] for c in calls if c[0] == "land_wait"] == [(MERGE_SHA, [])]
    assert _gated(calls) == [["bento-pdf"]]


def test_a_manifests_only_pr_reaches_land_wait_and_gates_the_changed_set(
    land_run_main,
):
    """The shared `manifests` role has no tag of its own; the changed set names its callers."""
    sim = Sim(
        polls=[at(M, "texbrain")],
        published={
            M: digests(authelia="a", bento_pdf="b", texbrain="t2"),
            P: digests(authelia="a", bento_pdf="b", texbrain="t1"),
        },
    )
    rc, out, calls = _land(
        land_run_main, ["k8s/roles/volume-snapshot/tasks/main.yml"], sim
    )
    assert "VERDICT: settled" in out, out
    assert rc == 0
    assert sim.annotations == _annotation("texbrain")
    assert _gated(calls) == [["texbrain"]]


def test_an_inventory_depends_on_edit_waits_on_the_dependent_tag(land_run_main):
    """One entry's `depends_on:` moves only the dependent's `flux/<tag>.yaml`, so only its
    footprint differs: texbrain gains an edge to bento-pdf, and bento-pdf is unchanged."""
    sim = Sim(
        polls=[at(M, "texbrain")],
        published={
            M: digests(bento_pdf="b", texbrain="t-with-edge"),
            P: digests(bento_pdf="b", texbrain="t"),
        },
    )
    rc, out, calls = _land(land_run_main, ["hosts/daniel-box/vars.yml"], sim)
    assert "VERDICT: settled" in out, out
    assert rc == 0
    assert sim.annotations == _annotation("texbrain")
    assert _gated(calls) == [["texbrain"]]


def test_a_failed_digests_read_waits_on_every_flux_owned_tag_and_says_so(
    land_run_main,
):
    """M's `digests.json` cannot be read, so the set widens to every listed Kustomization.

    The gate takes every `owner: flux` tag among them, and the landing names the widening.
    """
    sim = Sim(
        polls=[at(M, *FLUX)],
        published={
            M: promote_wait.WaitReadError("sha-M holds no digests.json"),
            P: digests(authelia="a", bento_pdf="b", texbrain="t"),
        },
    )
    rc, out, calls = _land(
        land_run_main, ["scripts/renderer/builders/workload.py"], sim
    )
    assert "VERDICT: settled" in out, out
    assert rc == 0
    assert "land-wait waited on every Kustomization: M's digests.json" in out
    assert _gated(calls) == [list(FLUX)]
