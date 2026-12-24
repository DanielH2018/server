"""When the soak Job's wait ends: at W, unless an alert that can fail it is pending there.

Every service of the fixture shares a 300s hold and sonarr also has a 3600s rule. `_soak_world.W`
ends at `T0 + 60 + W`, 450s after T0. `Episode` moves an alert through Prometheus' pending and
firing states as the fake clock moves. The property test runs under the profile
`tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/renderer/tests/flux_jobs/test_flux_soak_early_end.py
"""

from dataclasses import dataclass

import pytest
from hypothesis import given
from hypothesis import strategies as st

import flux_soak
from _soak_world import (
    LONGEST,
    SCRAPE,
    SERVICES,
    T0,
    W,
    R,
    World,
    alert,
    restart,
    run,
)

READY = T0 + 60
W_ENDS = READY + W
POLL = flux_soak.POLL_SECONDS


@dataclass(frozen=True)
class Episode:
    """One alert's life in seconds after T0. `clears` None keeps its fault to the end."""

    starts: int
    hold: int
    clears: int | None = None
    service: str = "sonarr"

    def state(self, now: float) -> str:
        at = now - T0
        if at < self.starts or (self.clears is not None and at >= self.clears):
            return "inactive"
        return "firing" if at >= self.starts + self.hold else "pending"


def play(world: World, *episodes: Episode) -> World:
    """`world` with sonarr changed too, whose Prometheus follows `episodes`."""
    world.new["sonarr"] = {"footprint": "2"}
    rows = [
        (alert(service=e.service, alertname=f"Down{i}"), e)
        for i, e in enumerate(episodes)
    ]
    then = world.on_sleep

    def step(world):
        then(world)
        states = [(row, T0 + e.starts, e.state(world.now)) for row, e in rows]
        world.alerts = [(row, at) for row, at, state in states if state == "firing"]
        world.pending_alerts = [
            (row, at) for row, at, state in states if state == "pending"
        ]

    world.on_sleep = step
    return world


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("HOSTNAME", "soak-abc-x1")
    return World()


def test_a_service_with_a_long_rule_waits_only_w_when_nothing_is_pending(
    world, tmp_path
):
    assert run(play(world), tmp_path) == (0, "")
    assert world.now == W_ENDS


@pytest.mark.parametrize(
    ("starts", "hold"), [(100, 600), (440, 60)], ids=["long-hold", "hold-under-w"]
)
def test_an_alert_pending_at_w_fails_the_soak_at_the_first_read_that_finds_it_firing(
    world, tmp_path, starts, hold
):
    play(world, Episode(starts, hold))
    assert run(world, tmp_path) == (1, "failed-services: sonarr\n")
    assert 0 <= world.now - (T0 + starts + hold) < POLL


def test_an_alert_pending_at_w_that_clears_passes_and_the_line_prints_the_whole_window(
    world, tmp_path, capsys
):
    play(world, Episode(100, 3600, clears=700))
    assert run(world, tmp_path) == (0, "")
    assert 0 <= world.now - (T0 + 700) < POLL
    out, err = capsys.readouterr()
    assert f"judged authelia, sonarr over {world.now - T0:.0f}s; pass" in out
    assert err.count("soak: waiting on pending: Down0 on sonarr\n") == 1


@pytest.mark.parametrize(
    ("second_starts", "code"),
    [(600, 1), (800, 0)],
    ids=["overlapping", "after-the-end"],
)
def test_an_alert_that_starts_after_w_counts_only_while_another_is_pending(
    world, tmp_path, second_starts, code
):
    play(world, Episode(100, 3600, clears=700), Episode(second_starts, 300))
    assert run(world, tmp_path)[0] == code


def test_a_restart_while_the_soak_waits_on_an_alert_fails(world, tmp_path, capsys):
    def crash(w):
        if w.now == W_ENDS + POLL:
            restart(w.pods["authelia"][0], w.now)

    world.on_sleep = crash
    play(world, Episode(100, 3600, clears=700))
    assert run(world, tmp_path) == (1, "failed-services: authelia\n")
    assert "restarted during the soak" in capsys.readouterr().err


def test_a_restart_before_w_fails_at_w_though_an_alert_is_pending(world, tmp_path):
    restart(world.pods["authelia"][0], T0 + 100)
    play(world, Episode(100, 3600))
    assert run(world, tmp_path) == (1, "failed-services: authelia\n")
    assert world.now == W_ENDS


# A hold longer than sonarr's longest rule stands for an alert that Prometheus stopped evaluating.
_STUCK = 100_000


@pytest.mark.parametrize(
    ("starts", "wait_seconds", "ends"),
    [
        (50, 600, READY + LONGEST),
        (440, 600, T0 + 440 + LONGEST),
        # The fake clock starts at T0 + 300.
        (440, 60, T0 + 300 + 60 + LONGEST),
    ],
    ids=["the-changed-services-hold", "a-late-alerts-own-hold", "the-jobs-deadline"],
)
def test_an_alert_that_stays_pending_passes_at_the_limit(
    world, tmp_path, starts, wait_seconds, ends
):
    play(world, Episode(starts, _STUCK))
    assert run(world, tmp_path, wait_seconds=wait_seconds) == (0, "")
    assert world.now == ends


def test_a_failed_read_while_the_soak_waits_on_an_alert_is_retried(world, tmp_path):
    def fail_once(w):
        if w.now == W_ENDS + POLL:
            w.query_errors["ALERTS{"] = [flux_soak.TransientError("Try again")]

    world.on_sleep = fail_once
    play(world, Episode(100, 3600, clears=700))
    assert run(world, tmp_path) == (0, "")
    assert world.query_errors["ALERTS{"] == []
    assert 0 <= world.now - (T0 + 700) < POLL


def test_an_alert_firing_at_t0_that_a_prometheus_restart_made_pending_ends_at_w(
    world, tmp_path
):
    world.prometheus_started = T0 + 200
    world.firing_at_t0 = [alert(service="sonarr", alertname="Down0")]
    play(world, Episode(250, 3600))
    assert run(world, tmp_path) == (0, "")
    assert world.now == W_ENDS


INPUTS = flux_soak.Inputs(
    revision=R,
    services=SERVICES,
    stabilise_seconds=60,
    scrape_seconds=SCRAPE,
    wait_seconds=600,
)


@st.composite
def _episode(draw) -> Episode:
    service = draw(st.sampled_from(sorted(SERVICES)))
    starts = draw(st.integers(min_value=0, max_value=2000))
    lasts = draw(st.none() | st.integers(min_value=1, max_value=4000))
    return Episode(
        starts,
        draw(st.integers(min_value=0, max_value=SERVICES[service]["for"])),
        None if lasts is None else starts + lasts,
        service,
    )


@given(st.lists(_episode(), max_size=3))
def test_the_soak_waits_past_w_exactly_while_an_alert_is_pending(episodes):
    world = play(World(), *episodes)
    verdict = flux_soak.soak(world.reads(), INPUTS)

    def states(now):
        return {e.state(now) for e in episodes}

    reads = [at for promql, at in world.queries if promql.startswith("ALERTS_FOR")]
    assert reads[0] == W_ENDS
    assert all(states(at) - {"inactive"} == {"pending"} for at in reads[:-1])
    assert bool(verdict.failures) == ("firing" in states(reads[-1]))
    assert verdict.window == reads[-1] - T0
    if "pending" in states(reads[-1]) and not verdict.failures:
        assert reads[-1] >= READY + LONGEST
    if any(e.clears is None and e.state(W_ENDS) != "inactive" for e in episodes):
        assert verdict.failures
