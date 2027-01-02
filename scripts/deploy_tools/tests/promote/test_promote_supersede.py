"""`decide` promoting T over a verification in flight (slice D7.5), as clean/flagged pairs.

Each case puts P, `prod`'s commit, in flight over `last-good`'s c0 and publishes T at
master's tip, then runs `promote.decide` with `supersede_on` passed as an argument rather
than patched. A case that supersedes returns at once. A case that refuses falls back to the
in-flight wait, whose fake clock moves `last-good` to P after 90 seconds, so the refusal
reads as a promotion that waited 90 seconds and supersedes nothing.
ADR-0020 records when a promotion supersedes another.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_promote_supersede.py
"""

import dataclasses

import pytest
from _promote_fakes import NOW, World, bundle_files, digest_of
from renderer.renderer_lib.snapshot import SnapshotClaim, snapshot_files
from test_verify_promotion import Clock

from deploy_tools import promote


def files(**footprints: str) -> dict[str, bytes]:
    body = {
        n.replace("_", "-"): {"own": v, "footprint": v} for n, v in footprints.items()
    }
    body["_unclassified"] = {"own": "u", "footprint": "u"}
    return bundle_files(body)


@pytest.fixture
def world(tmp_path):
    """c0 is `last-good` and P is `prod` with headlamp changed; T at the tip changes sonarr."""
    world = World(tmp_path)
    c0, p, _, tip = world.commits
    world.store(digest_of(c0), files(headlamp="a", sonarr="s"))
    world.set_last_good(c0)
    world.set_prod(p, files=files(headlamp="b", sonarr="s"))
    world.publish(tip, files=files(headlamp="b", sonarr="t"))
    return world


def _decide(
    world, on: bool = True, p: str | None = None
) -> tuple[promote.Decision, Clock]:
    p = p or world.commits[1]

    def settle(now: float) -> None:
        if now >= 90:  # P's run settles good and moves last-good to P
            world.set_last_good(p)

    clock = Clock(settle)
    reads = promote.live_reads(world.clients(), world.repo, "master", NOW)
    reads = dataclasses.replace(reads, sleep=clock.sleep, clock=clock)
    return promote.decide(reads, supersede_on=on), clock


def _waited(decision, clock, world) -> bool:
    tip = world.commits[-1]
    return (decision.verdict, decision.target, decision.supersedes, clock.now) == (
        "promote",
        tip,
        "",
        90,
    )


def test_a_disjoint_t_supersedes_p_at_once_and_verifies_against_last_good_is_clean(
    world,
):
    c0, p, _, tip = world.commits
    decision, clock = _decide(world)
    assert (decision.verdict, decision.target, decision.supersedes) == (
        "promote",
        tip,
        p,
    )
    assert clock.now == 0
    assert decision.bundles["prod"] == files(headlamp="a", sonarr="s"), (
        "T's changed set is taken against last-good's bundle, so it holds P's headlamp"
    )
    assert decision.reset_digest == digest_of(c0)


def test_a_p_already_failing_settles_first_is_flagged(world, capsys):
    _, p, *_ = world.commits
    world.transport.statuses[p] = {"flux/headlamp": "failure"}
    decision, clock = _decide(world)
    assert _waited(decision, clock, world)
    assert "P already reads failure for headlamp" in capsys.readouterr().err


def test_a_t_that_changes_what_p_is_verifying_waits_is_flagged(world, capsys):
    tip = world.commits[-1]
    world.publish(tip, files=files(headlamp="c", sonarr="t"))
    decision, clock = _decide(world)
    assert _waited(decision, clock, world)
    assert "T changes headlamp, which P is still verifying" in capsys.readouterr().err


def test_a_p_that_itself_superseded_a_run_is_not_superseded_is_flagged(world):
    _, p, *_ = world.commits
    world.transport.tags["superseding"] = digest_of(p)
    decision, clock = _decide(world)
    assert _waited(decision, clock, world)


@pytest.mark.parametrize("name", ["longhorn", "flux", "cluster-vars"])
def test_a_t_in_a_name_with_its_own_window_waits_is_flagged(world, capsys, name):
    _, p, _, tip = world.commits
    key = name.replace("-", "_")
    world.store(
        digest_of(world.commits[0]), files(headlamp="a", sonarr="s", **{key: "x"})
    )
    world.set_prod(p, files=files(headlamp="b", sonarr="s", **{key: "x"}))
    world.publish(tip, files=files(headlamp="b", sonarr="s", **{key: "y"}))
    decision, clock = _decide(world)
    assert _waited(decision, clock, world)
    assert f"T's own change holds {name}" in capsys.readouterr().err


def test_a_widened_p_waits_is_flagged(world, capsys):
    _, p, *_ = world.commits
    widened = files(headlamp="b", sonarr="s")
    widened.pop("digests.json")
    world.set_prod(p, files=widened)
    decision, clock = _decide(world)
    assert _waited(decision, clock, world)
    assert "P's set widened to every name" in capsys.readouterr().err


def test_a_t_that_changes_a_snapshot_role_waits_is_flagged(world, capsys):
    """A failed snapshot-role revision holds without a reset, which supersession does not compose."""
    tip = world.commits[-1]
    snapshot = snapshot_files(
        "sonarr",
        "1111aaaa",
        {"sonarr-config": SnapshotClaim("media", "sonarr:5")},
        "img:1",
        3,
        600,
        5,
        540,
        {"flux_snapshot.py": "s"},
    )
    target = files(headlamp="b", sonarr="t")
    target.update(
        {f"cluster/sonarr-snapshot/{n}": t.encode() for n, t in snapshot.items()}
    )
    world.publish(tip, files=target)
    decision, clock = _decide(world)
    assert _waited(decision, clock, world)
    assert decision.stateful == ("sonarr",)
    assert "a forward-only tag or a snapshot role" in capsys.readouterr().err


def _with_sonarr_suspended(headlamp: str, sonarr: str) -> dict[str, bytes]:
    return bundle_files(
        {
            "headlamp": {"own": headlamp, "footprint": headlamp},
            "sonarr": {"own": sonarr, "footprint": sonarr, "suspended": True},
            "_unclassified": {"own": "u", "footprint": "u"},
        }
    )


def test_a_suspended_change_holds_only_after_p_settles_is_flagged(world):
    c0, p, _, tip = world.commits
    world.store(digest_of(c0), _with_sonarr_suspended("a", "s"))
    world.set_prod(p, files=_with_sonarr_suspended("b", "s"))
    world.publish(tip, files=_with_sonarr_suspended("b", "t"))
    decision, clock = _decide(world)
    assert (decision.verdict, clock.now) == ("held", 90)
    assert decision.hold == f"{tip} suspended-changed=sonarr"


def test_a_t_the_forward_only_gate_refuses_holds_only_after_p_settles_is_flagged(
    world,
):
    pins = "k8s/roles/system-upgrade/defaults/main.yml"
    flagged = {"k8s/roles/longhorn/defaults/main.yml": "flux_forward_only: true\n"}
    del world.transport.tags[f"sha-{world.commits[-1]}"]
    p = world.commit_files("P", {pins: "k3s_longhorn_version: v1.12.1\n", **flagged})
    t = world.commit_files("T", {pins: "k3s_longhorn_version: v1.13.0\n"})
    world.set_prod(p, files=files(headlamp="b", sonarr="s"))
    world.publish(t, files=files(headlamp="b", sonarr="t"))
    decision, clock = _decide(world, p=p)
    assert (decision.verdict, decision.hold, clock.now) == ("held", t, 90)
    assert "fails the forward-only gate" in decision.reason


@pytest.mark.parametrize("alone", ["P", "T"])
def test_a_serial_commit_shares_no_verification_is_flagged(world, capsys, alone):
    tip = world.commits[-1]
    paths = {"P": "k8s/roles/headlamp/a.yml", "T": "k8s/roles/sonarr/a.yml"}
    paths[alone] = "k8s/services.yml"
    del world.transport.tags[f"sha-{tip}"]
    p = world.commit_files("P", {paths["P"]: "p"})
    t = world.commit_files("T", {paths["T"]: "t"})
    world.set_prod(p, files=files(headlamp="b", sonarr="s"))
    world.publish(t, files=files(headlamp="b", sonarr="t"))
    decision, clock = _decide(world, p=p)
    assert (decision.target, decision.supersedes, clock.now) == (t, "", 90)
    serial = {"P": p, "T": t}[alone]
    assert f"{serial} deploys alone" in capsys.readouterr().err
