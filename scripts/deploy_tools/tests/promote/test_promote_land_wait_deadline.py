"""`land-wait`'s deadline: a substituting promotion, and an earlier commit's
verification in flight.

`Sim` is in `_land_wait_fakes.py`; the other outcomes are tested in
test_promote_land_wait.py.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_promote_land_wait_deadline.py
"""

import math
from datetime import UTC, datetime, timedelta

import pytest

from deploy_tools import forge, forge_state
from deploy_tools.chained_timeout import OCI_INTERVAL_S
from deploy_tools.flux_host import FluxHost
from lib.repo_paths import REPO
from deploy_tools.promote_lib import reboot_window
from deploy_tools.promote_lib import verify_promotion as vp
from deploy_tools.promote_lib import wait as promote_wait
from deploy_tools.promote_lib import wait_reads
from _land_wait_fakes import (
    D,
    M,
    P,
    Sim,
    at,
    kustomization,
    publish_pipeline_s,
    substituting_promote_timeout,
)
from _promote_fakes import GHCR_404_TRACE, GHCR_404_TRACE_TEXT, FakeTransport, digest_of
from test_promote_land_wait import SOAK_PUBLISHED

SUNDAY = datetime(2026, 10, 18, tzinfo=UTC)


def test_the_land_wait_timeout_covers_a_substituting_promotion_plus_the_publish_pipeline():
    """Against the default `land.sh` reaches through `run_land_wait`."""
    margin = promote_wait.LAND_WAIT_TIMEOUT_S - substituting_promote_timeout()
    assert margin >= publish_pipeline_s(), (
        f"land-wait gives up {margin}s after verify would, inside the "
        f"{publish_pipeline_s()}s render and publish may take"
    )


_GROWN_SOAK = "4110s"


# What `verify` waits past the soak: the source's poll and the largest `retryInterval`.
_TAIL = OCI_INTERVAL_S + 2 * 60


def _with_soak(commit: str, timeout: str | None) -> list[dict]:
    soak = kustomization("soak", f"master@sha1:{commit}", ready=False)
    if timeout is not None:
        soak["spec"]["timeout"] = timeout
    return [*at(commit, "bento-pdf"), soak]


@pytest.mark.parametrize("listed", [_GROWN_SOAK, None])
def test_a_promotion_verify_still_counts_on_time_settles_only_with_the_soak_deadline(
    listed,
):
    """M promotes after the publish pipeline and `verify`'s full wait on a grown soak.

    The red half lists `soak` with no `timeout`, which leaves the one-tag constant: the wait
    gives up first.
    """
    covered_at = 4110 + _TAIL + publish_pipeline_s()
    assert covered_at > promote_wait.LAND_WAIT_TIMEOUT_S
    polls = [_with_soak(P, listed)] * _polls_until(covered_at) + [_with_soak(M, listed)]
    sim = Sim(polls=polls, published=SOAK_PUBLISHED, soak={M: ["success"]})
    result = sim.wait()
    expected = "settled" if listed else "gave-up"
    assert result.verdict == expected, result.detail


def _polls_until(seconds: int) -> int:
    """The number of polls before the first one at or past `seconds`."""
    return -(-seconds // promote_wait.POLL_S)


def test_a_promotion_after_decides_full_in_flight_wait_settles():
    """M's `decide` waits out P's verification, then M promotes.

    P stays in flight for `IN_FLIGHT_WAIT_S`, and M is covered a substituting promotion and
    the publish pipeline after that.
    """
    in_flight_polls = _polls_until(vp.IN_FLIGHT_WAIT_S)
    covered_at = (
        vp.IN_FLIGHT_WAIT_S + substituting_promote_timeout() + publish_pipeline_s()
    )
    sim = Sim(
        polls=[at(P)] * _polls_until(covered_at) + [at(M)],
        in_flight=[P] * in_flight_polls + [None],
    )
    result = sim.wait()
    assert (result.verdict, result.revision) == ("settled", M), result.detail


def test_an_in_flight_wait_that_never_ends_stops_moving_the_deadline():
    """`decide` gives up at IN_FLIGHT_WAIT_S, so the wait gives up a timeout after that."""
    sim = Sim(polls=[at(P)], in_flight=[P])
    result = sim.wait()
    assert (result.verdict, result.cause) == ("gave-up", "promote-timeout")
    waited = sim.sleeps * promote_wait.POLL_S
    assert (
        vp.IN_FLIGHT_WAIT_S
        < waited
        <= vp.IN_FLIGHT_WAIT_S + promote_wait.LAND_WAIT_TIMEOUT_S
    )


@pytest.mark.parametrize(
    "in_flight",
    [M, D, promote_wait.WaitReadError("prod's manifest has no revision")],
    ids=["the-merge-itself", "a-later-commit", "an-unreadable-prod"],
)
def test_only_an_earlier_commit_in_flight_moves_the_deadline(in_flight):
    """The base timeout already covers a verification of M or of a commit after it."""
    sim = Sim(polls=[at(P)], in_flight=[in_flight])
    assert sim.wait().verdict == "gave-up"
    assert sim.sleeps == math.ceil(
        promote_wait.LAND_WAIT_TIMEOUT_S / promote_wait.POLL_S
    )


def _prod_transport(prod: str, last_good: str, revision: str | None) -> FakeTransport:
    transport = FakeTransport()
    transport.tags["prod"] = digest_of(prod)
    transport.tags["last-good"] = digest_of(last_good)
    annotations = (
        {} if revision is None else {forge_state.REVISION_ANNOTATION: revision}
    )
    transport.manifests["prod"] = {"annotations": annotations}
    return transport


def _forge(transport: FakeTransport) -> forge.Forge:
    return forge.Forge(
        forge.Registry(transport, None),
        forge.GitHub(transport, lambda: None),
        forge.Cosign(),
    )


def test_prod_at_last_good_reads_as_nothing_in_flight():
    transport = _prod_transport("g", "g", f"master@sha1:{P}")
    assert wait_reads._in_flight(_forge(transport)) is None


def test_prod_without_a_revision_is_a_read_error():
    transport = _prod_transport("t", "g", None)
    with pytest.raises(promote_wait.WaitReadError, match="revision"):
        wait_reads._in_flight(_forge(transport))


def test_a_404_on_prod_beside_last_good_is_a_read_error():
    transport = _prod_transport("t", "g", f"master@sha1:{P}")
    transport.forced["prod"] = 404
    transport.forced_headers = GHCR_404_TRACE
    with pytest.raises(forge.ForgeError, match="prod reads absent") as raised:
        wait_reads._in_flight(_forge(transport))
    assert GHCR_404_TRACE_TEXT in str(raised.value)


def test_the_live_reads_wire_the_in_flight_read_to_prod():
    transport = _prod_transport("t", "g", f"master@sha1:{P}")
    reads = wait_reads.live_wait_reads(_forge(transport), REPO, host=FluxHost())
    assert reads.in_flight() == P


def test_the_live_reboot_read_takes_the_schedule_from_its_own_checkout(
    tmp_path,
):
    schedule = reboot_window.read_schedule(REPO)
    reboot = SUNDAY + timedelta(
        days=schedule.weekday,
        hours=schedule.hour,
        minutes=schedule.minute + schedule.delay_min,
    )
    reads = wait_reads.live_wait_reads(
        _forge(FakeTransport()), tmp_path, FluxHost(), now=lambda: reboot
    )
    assert reads.reboot_window() == (
        schedule.recovery_min * 60,
        reboot + timedelta(minutes=schedule.recovery_min),
    )


@pytest.mark.parametrize(
    "in_flight", [P, None], ids=["an-earlier-commit-in-flight", "nothing-in-flight"]
)
def test_the_cap_ends_the_wait_whatever_is_in_flight(in_flight):
    """A lander killed at a fixed time passes what its deadline leaves."""
    sim = Sim(polls=[at(P)], in_flight=[in_flight])
    result = promote_wait.land_wait(sim.reads(), M, [], cap_s=1800)
    assert (result.verdict, result.cause) == ("gave-up", "promote-timeout")
    assert sim.sleeps * promote_wait.POLL_S == 1800
