"""A landing whose promotion gates no tag gives its slot up before its verdict.

Each case runs one landing's real promotion wait (`promotion.wait_on_promotion` over
`promote_wait.land_wait` and a `Sim`) inside a real slot, and reads whether that slot is held
at every poll of the wait. The slots are lock files in the test's own turn
directory (`turn.TURN_DIR_ENV`).

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_slots_no_tag.py
"""

from dataclasses import replace

import pytest

from _land_fakes import Fakes, make_landing
from _land_wait_fakes import M, P, Sim, at, digests
from deploy_tools.land_lib import promotion, slots
from deploy_tools.land_lib.outcome import Outcome, Verdict
from deploy_tools.promote_lib import wait as promote_wait

_UNCHANGED = {M: digests(sonarr="s"), P: digests(sonarr="s")}
_SONARR_MOVED = {M: digests(sonarr="t"), P: digests(sonarr="s")}


def _on_the_lock_files():
    ln, _ = make_landing(Fakes())
    ln.tools = replace(ln.tools, try_slot=None)
    return ln


def _wait_in_a_slot(sim: Sim, held: list) -> None:
    """Run a landing's promotion wait in a slot, adding whether the slot is held at each poll."""
    ln = _on_the_lock_files()
    ln.merge_sha = M

    def sleep(_seconds):
        held.append(slots._held_by_another(slots.lock_of(ln), slots.SLOT_NAMES))
        sim.sleeps += 1

    def land_wait(
        sha, services, primary, cap_s, window_grace_s, on_root_alone, on_ready
    ):
        return promote_wait.land_wait(
            replace(sim.reads(), sleep=sleep),
            sha,
            services,
            cap_s=cap_s,
            window_grace_s=window_grace_s,
            on_root_alone=on_root_alone,
            on_ready=on_ready,
        )

    ln.tools = replace(ln.tools, flux=replace(ln.tools.flux, land_wait=land_wait))
    with slots.held(ln):
        promotion.wait_on_promotion(ln)


def test_a_homelab_only_landing_waits_on_without_its_slot():
    held = []
    _wait_in_a_slot(Sim(polls=[at(P), at(M)], published=_UNCHANGED), held)
    assert held == [False]


@pytest.mark.parametrize(
    "sim",
    [
        Sim(polls=[at(P, "sonarr"), at(M, "sonarr")], published=_SONARR_MOVED),
        Sim(polls=[at(P), at(M)], published={P: digests(sonarr="s")}),
    ],
    ids=["a-tag-in-the-changed-set", "the-changed-set-unread"],
)
def test_a_landing_that_may_gate_a_tag_keeps_its_slot(sim):
    held = []
    _wait_in_a_slot(sim, held)
    assert held == [True]


def test_a_homelab_only_landing_without_its_slot_still_ends_deploy_failed_on_a_hold():
    sim = Sim(
        polls=[at(P)], holds=["none", "held by the operator"], published=_UNCHANGED
    )
    held = []
    with pytest.raises(Outcome) as ended:
        _wait_in_a_slot(sim, held)
    assert ended.value.verdict == Verdict.DEPLOY_FAILED
    assert held == [False]
