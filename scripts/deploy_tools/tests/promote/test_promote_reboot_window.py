"""The weekly reboot's no-promotion window: its derivation, `decide`'s `deferred`, the cron, land-wait.

ADR-0020 records the weekly reboot window. `World` commits the
committed schedule (`REBOOT_YAML`): the cron fires Sunday 07:30 UTC, the hosts go down at
07:35, and M2's mute ends at 08:15.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_promote_reboot_window.py
"""

import dataclasses
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from _land_wait_fakes import M, P, Sim, at
from _promote_fakes import REBOOT_YAML, World, bundle_files
from lib import yaml_fast
from lib.json_types import as_object
from lib.repo_paths import REPO
from test_promote_decide_verification import Clock

from deploy_tools import promote
from deploy_tools import promotion_window
from deploy_tools.promote_lib import reboot_window
from deploy_tools.promote_lib import wait as promote_wait
from renderer.renderer_lib.bundle import tag_kustomization

WORKFLOW = REPO / ".github" / "workflows" / "promote.yml"
# A Sunday, and the instants around its reboot.
SUNDAY = datetime(2026, 10, 18, tzinfo=UTC)
END = SUNDAY.replace(hour=8, minute=15)


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def _schedule(text: str, tmp_path: Path) -> promotion_window.Schedule:
    path = tmp_path / reboot_window.SOURCE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return reboot_window.read_schedule(tmp_path)


def _cron(workflow: dict) -> str:
    # YAML 1.1 reads the bare key `on` as the boolean True.
    triggers = workflow.get("on", workflow.get(True))
    assert triggers is not None
    return triggers["schedule"][0]["cron"]


def _reads(world, now: datetime, clock: Clock) -> promote.Reads:
    reads = promote.live_reads(world.clients(), world.repo, "master", now)
    return dataclasses.replace(reads, sleep=clock.sleep, clock=clock)


def _settled_world(world) -> str:
    """`prod` and `last-good` on c1, so nothing is in flight, and the tip published."""
    _, c1, _, tip = world.commits
    world.set_prod(c1)
    world.set_last_good(c1)
    world.publish(tip)
    return tip


def test_the_window_derives_from_the_reboot_variables_is_clean(tmp_path):
    """The red half is the moved hour: code reading a literal 7 still holds 05:10 inside."""
    committed = _schedule(REBOOT_YAML, tmp_path / "committed")
    two_and_a_half_hours = 150 * 60
    at_0510 = SUNDAY.replace(hour=5, minute=10)
    assert promotion_window.window(committed, two_and_a_half_hours, at_0510) == (
        SUNDAY.replace(hour=5, minute=5),
        END,
    )
    assert promotion_window.window(committed, two_and_a_half_hours, END) is None

    moved = _schedule(
        REBOOT_YAML.replace("weekly_reboot_hour: 7", "weekly_reboot_hour: 9"),
        tmp_path / "moved",
    )
    assert promotion_window.window(moved, two_and_a_half_hours, at_0510) is None
    assert promotion_window.window(moved, two_and_a_half_hours, at_0510.replace(hour=7))


@pytest.mark.parametrize(
    "edit",
    [
        ("weekly_reboot_hour: 7", "weekly_reboot_hour: '{{ reboot_hour }}'"),
        ("weekly_reboot_mute_recovery_minutes: 40\n", ""),
        ("weekly_reboot_timezone: UTC", "weekly_reboot_timezone: America/Chicago"),
        ("weekly_reboot_weekday: 0", "weekly_reboot_weekday: 7"),
    ],
    ids=["a Jinja string", "a missing key", "a zone other than UTC", "out of range"],
)
def test_an_unusable_schedule_is_a_read_error(tmp_path, edit):
    with pytest.raises(reboot_window.ReadError):
        _schedule(REBOOT_YAML.replace(*edit), tmp_path)


def test_the_workflows_cron_is_the_derived_window_end_is_clean():
    workflow: dict = as_object(
        yaml_fast.safe_load(WORKFLOW.read_text(encoding="utf-8")), WORKFLOW.name
    )
    assert _cron(workflow) == promotion_window.end_cron(
        reboot_window.read_schedule(REPO)
    )


def test_a_reboot_moved_without_the_cron_is_flagged(tmp_path):
    workflow: dict = as_object(
        yaml_fast.safe_load(WORKFLOW.read_text(encoding="utf-8")), WORKFLOW.name
    )
    moved = _schedule(
        REBOOT_YAML.replace("weekly_reboot_hour: 7", "weekly_reboot_hour: 9"), tmp_path
    )
    assert promotion_window.end_cron(moved) == "15 10 * * 0"
    assert _cron(workflow) != promotion_window.end_cron(moved)


def _no_sleep(seconds: float) -> None:
    pytest.fail(f"decide waited {seconds}s in its job")


def _long_world(world) -> str:
    """T changes `sonarr`, whose Kustomization times out at 2h, so T's window is long."""
    _, c1, _, tip = world.commits
    digests = {"_unclassified": {"own": "u", "footprint": "u"}}
    world.set_prod(
        c1, files=bundle_files({**digests, "sonarr": {"own": "a", "footprint": "a"}})
    )
    world.set_last_good(c1)
    sonarr = tag_kustomization("sonarr", substitutes=False, timeout="2h")
    world.publish(
        tip,
        files=bundle_files(
            {**digests, "sonarr": {"own": "b", "footprint": "b"}},
            sonarr=yaml.safe_dump(sonarr),
        ),
    )
    return tip


def test_a_run_inside_ts_window_ends_deferred_moves_nothing_and_never_sleeps(world):
    tip = _settled_world(world)
    reads = _reads(world, END - timedelta(minutes=30), Clock())
    decision = promote.decide(dataclasses.replace(reads, sleep=_no_sleep))
    assert decision.verdict == "deferred"
    assert decision.target == ""
    assert tip in decision.reason and "no-promotion window" in decision.reason


def test_the_window_opens_ts_own_timeout_before_the_reboot(tmp_path):
    """At 06:00 a T that verifies in minutes promotes, and one with a 2h chain defers."""
    six = SUNDAY.replace(hour=6)
    (tmp_path / "short").mkdir()
    short = World(tmp_path / "short")
    tip = _settled_world(short)
    decision = promote.decide(_reads(short, six, Clock()))
    assert (decision.verdict, decision.target) == ("promote", tip)

    (tmp_path / "long").mkdir()
    long = World(tmp_path / "long")
    tip = _long_world(long)
    decision = promote.decide(_reads(long, six, Clock()))
    assert decision.verdict == "deferred", decision.reason
    assert tip in decision.reason


# One hour left: the live read counts down a poll at a time, then reads None at the window's end.
LEFT = 3600
COUNTDOWN = [
    *(
        (LEFT - n * promote_wait.POLL_S, END)
        for n in range(LEFT // promote_wait.POLL_S)
    ),
    None,
]


def test_a_merge_inside_the_window_gives_up_from_its_end_not_from_the_merge(capsys):
    """The red half is the same wait with no window, which gives up at the base timeout."""
    inside = Sim(polls=[at(P)], reboot_window=COUNTDOWN)
    result = inside.wait()
    assert result.verdict == "gave-up"
    waited = inside.sleeps * promote_wait.POLL_S
    assert waited >= LEFT + promote_wait.LAND_WAIT_TIMEOUT_S
    assert "Sun 08:15 UTC" in capsys.readouterr().out

    outside = Sim(polls=[at(P)])
    assert outside.wait().verdict == "gave-up"
    assert outside.sleeps == math.ceil(
        promote_wait.LAND_WAIT_TIMEOUT_S / promote_wait.POLL_S
    )


@pytest.mark.parametrize(
    "grace, waited",
    [(7200, 1800 + 3600), (1200, 1800 + 1200), (0, 1800)],
    ids=["room-for-the-window", "room-for-part-of-it", "no-room"],
)
def test_the_window_moves_the_landers_cap_by_its_remaining_length(grace, waited):
    """A capped wait that meets the window waits it out, up to the grace its unit leaves.

    With no grace the cap ends the wait at 1800s, inside the window, which is the `gave-up`
    the issue reported for a Sunday merge whose promotion was only deferred.
    """
    sim = Sim(polls=[at(P)], reboot_window=COUNTDOWN)
    result = promote_wait.land_wait(
        sim.reads(), M, [], cap_s=1800, window_grace_s=grace
    )
    assert (result.verdict, result.cause) == ("gave-up", "promote-timeout")
    assert sim.sleeps * promote_wait.POLL_S == waited
