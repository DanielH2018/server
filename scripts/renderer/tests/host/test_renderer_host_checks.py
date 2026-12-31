"""The check list a host package installs, the timers it writes, and the specs the render refuses.

Run: uv run pytest scripts/renderer/tests/host/test_renderer_host_checks.py
"""

from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from renderer.renderer_lib import host as host_mode
from renderer.renderer_lib.cluster import RenderRefused
from renderer.renderer_lib.host_checks import CHECK_LIST, component_checks
from renderer.renderer_lib.host_sources import check_defaults

UNITS = "/usr/lib/systemd/system"
UNIT = "ExecStart=/usr/lib/homelab/beat --config /etc/homelab/beat.json\n"
SCRIPT = "DEADLINE_S=900\nwrite_check_textfile beat 1 x $DEADLINE_S\n"
# `Persistent=` is a setting the render does not write, so the component ships this file.
TIMER = 'OnCalendar={{ checks["beat"].on_calendar }}\nPersistent=true\n'
NAME = "homelab-beat.timer"


def _render(
    hosts,
    checks: dict,
    *,
    unit: str = UNIT,
    script: str = SCRIPT,
    config: str = "{}",
    timer: str | None = TIMER,
    when: str | None = None,
):
    """daniel-pi0's package with one component listing `checks`; `timer=None` ships no timer file."""
    enable = {"target": "timers.target", "when": when} if when else "timers.target"
    component = {
        "files": [
            {"src": "unit", "dst": f"{UNITS}/homelab-beat.service"},
            {"src": "script.j2", "dst": "/usr/lib/homelab/beat"},
            {"src": "config", "dst": "/etc/homelab/beat.json"},
        ],
        "enable": {NAME: enable},
        "checks": checks,
    }
    sources = {"unit": unit, "script.j2": script, "config": config}
    if timer is not None:
        component["files"].append({"src": "timer.j2", "dst": f"{UNITS}/{NAME}"})
        sources["timer.j2"] = timer
    root = hosts({"components": ["beat"]}, {"beat": component}, sources)
    return host_mode.render_host("daniel-pi0", root)


SHARED = {"timer": NAME, "about": "Beats. Down means it `stopped`."}
# Two five-minute periods plus 300 seconds is 900, the deadline SCRIPT writes.
ENTRY = SHARED | {"on_calendar": "*:0/5"}
BEAT = {"beat": ENTRY}


def _series(package, name="homelab_check_expected_deadline_seconds") -> list[str]:
    text = package.files[CHECK_LIST][0].decode()
    return [line for line in text.splitlines() if line.startswith(f"{name}{{")]


def test_the_list_carries_each_check_with_its_severity_own_rule_and_deadline(hosts):
    checks = {
        "beat": ENTRY | {"severity": "critical"},
        # A second check of the same timer reads the first one's schedule and deadline.
        "bea": SHARED | {"own_rule": "BeatFailed"},
    }
    script = SCRIPT + 'recheck_if_down "$SUCCESS"\n'
    assert _series(_render(hosts, checks, script=script)) == [
        'homelab_check_expected_deadline_seconds{check="bea",severity="warning",'
        'own_rule="BeatFailed"} 900',
        'homelab_check_expected_deadline_seconds{check="beat",severity="critical"} 900',
    ]


def test_a_second_check_of_a_timer_may_write_a_deadline_of_its_own(hosts):
    script = "".join(
        f'write_check_textfile {name} 1 "$(date +%s)" {seconds}\n'
        for name, seconds in (("beat", 900), ("bea", 1800))
    )
    checks = BEAT | {"bea": SHARED | {"deadline_s": 1800}}
    assert _series(_render(hosts, checks, script=script)) == [
        'homelab_check_expected_deadline_seconds{check="bea",severity="warning"} 1800',
        'homelab_check_expected_deadline_seconds{check="beat",severity="warning"} 900',
    ]


@pytest.mark.parametrize(
    "sources",
    [
        {"script": "DEADLINE_S = 700\nCHECK = 'beat'\n"},
        {"script": "# beat\n", "config": '{"deadline_s": 700}'},
        {"script": "# beat\n", "unit": UNIT + "Environment=DEADLINE_S=700\n"},
        {"script": "# beat\n", "unit": UNIT.replace("--config", "--deadline-s 700 -c")},
        {
            "script": "",
            "unit": "ExecStartPost=/bin/bash -c 'write_check_textfile beat 1 "
            '"$(date +%%s)" 700\'\n',
        },
    ],
    ids=["python", "json-config", "environment", "option", "unit"],
)
def test_the_deadline_is_read_back_wherever_a_producer_holds_it(hosts, sources):
    checks = {"beat": ENTRY | {"deadline_s": 700}}
    assert _series(_render(hosts, checks, **sources)) == [
        'homelab_check_expected_deadline_seconds{check="beat",severity="warning"} 700'
    ]


def test_the_list_carries_each_checks_unit_and_what_it_is_about(hosts):
    assert _series(_render(hosts, BEAT), "homelab_check_info") == [
        'homelab_check_info{check="beat",unit="homelab-beat",'
        'about="Beats. Down means it `stopped`."} 1'
    ]


def test_the_timer_and_the_script_read_what_the_entry_owns(hosts):
    script = SCRIPT.replace("900", '{{ checks["beat"].deadline_s }}')
    package = _render(hosts, BEAT, script=script)
    assert package.files[f"{UNITS}/{NAME}"][0] == b"OnCalendar=*:0/5\nPersistent=true\n"
    assert _series(package)[0].endswith(" 900")


def test_a_timer_the_component_ships_no_file_for_is_written_with_its_schedule(hosts):
    # A second check of the same timer must not read the written file as a shipped one.
    package = _render(
        hosts, BEAT | {"bea": SHARED}, script=SCRIPT + "# bea\n", timer=None
    )
    text, mode = package.files[f"{UNITS}/{NAME}"]
    settings = [line for line in text.decode().splitlines() if not line.startswith("#")]
    assert settings == [
        "[Unit]",
        "Description=Schedule of homelab-beat.service",
        "",
        "[Timer]",
        "OnCalendar=*:0/5",
        "AccuracySec=1s",
        "",
        "[Install]",
        "WantedBy=timers.target",
    ]
    assert mode == 0o644


def test_a_check_whose_timer_the_host_does_not_enable_is_not_expected(hosts):
    package = _render(hosts, BEAT, when="1 > 2", timer=None)
    assert CHECK_LIST not in package.files
    assert f"{UNITS}/{NAME}" not in package.files


def _resolve(schedule: dict, lender: dict | None = None) -> dict:
    spec = {"enable": {NAME: "timers.target"}, "checks": {"beat": SHARED | schedule}}
    return component_checks(spec, lender or {}, "beat")["beat"]


@given(
    minutes=st.sampled_from([1, 2, 3, 4, 5, 6, 10, 12, 15, 20, 30]),
    start=st.integers(0, 59),
    form=st.sampled_from(["*:{}/{}", "*-*-* *:{:02d}/{}:00"]),
)
def test_a_minute_step_derives_two_periods_and_five_minutes(minutes, start, form):
    schedule = {"on_calendar": form.format(start % minutes, minutes)}
    assert _resolve(schedule)["deadline_s"] == 2 * 60 * minutes + 300
    assert _resolve({"every": f"{minutes}min"})["deadline_s"] == 2 * 60 * minutes + 300


@pytest.mark.parametrize(
    "on_calendar",
    [
        # Neither repeats evenly over the hour, so no one period holds.
        "*:0/7",
        "*:7/5",
        "hourly",
        "*-*-* 06:40:00",
    ],
)
def test_a_schedule_with_no_minute_step_takes_a_written_deadline(on_calendar):
    with pytest.raises(RenderRefused, match="takes a deadline_s"):
        _resolve({"on_calendar": on_calendar})
    assert _resolve({"on_calendar": on_calendar, "deadline_s": 60})["deadline_s"] == 60


def test_a_borrower_has_each_lent_check_whose_timer_it_enables(tmp_path: Path):
    lender = tmp_path / "lender"
    lender.mkdir()
    (lender / "component.yml").write_text(
        "enable: {homelab-a.timer: timers.target, homelab-b.timer: timers.target}\n"
        "checks:\n"
        '  a: {timer: homelab-a.timer, about: A., on_calendar: "*:0/5"}\n'
        '  b: {timer: homelab-b.timer, about: B., on_calendar: "*:0/5"}\n'
    )
    borrower = {"component": "lender", "enable": {"homelab-a.timer": "timers.target"}}
    assert check_defaults(borrower, tmp_path / "borrower") == {
        "checks": {
            "a": {
                "timer": "homelab-a.timer",
                "about": "A.",
                "on_calendar": "*:0/5",
                "deadline_s": 900,
            }
        }
    }


@pytest.mark.parametrize(
    ("checks", "sources", "message"),
    [
        (
            {"beat": ENTRY | {"timer": "homelab-typo.timer"}},
            {},
            "enable map does not hold",
        ),
        ({"beat": NAME}, {}, "is not a check name mapped"),
        ({"beat": ENTRY | {"severity": "info"}}, {}, "is not a check name mapped"),
        ({"beat": {"timer": NAME}}, {}, "is not a check name mapped"),
        ({"beat": ENTRY | {"about": 'a "b"'}}, {}, "is not a check name mapped"),
        ({"beat": ENTRY | {"about": "a" * 151}}, {}, "is not a check name mapped"),
        ({"beat": SHARED | {"every": "1h"}}, {}, "is not a check name mapped"),
        ({"beat": ENTRY | {"deadline_s": "900"}}, {}, "is not a check name mapped"),
        ({"beat": SHARED}, {}, "exactly one entry that names homelab-beat.timer"),
        ({"beat": ENTRY | {"every": "5min"}}, {}, "only one of the two"),
        (BEAT | {"bea": ENTRY}, {}, "exactly one entry that names homelab-beat.timer"),
        (
            {"beat": SHARED | {"every": "5min"}},
            {"timer": None},
            "counts from its last run",
        ),
        (
            {"pulse": ENTRY},
            {"timer": "OnCalendar=*:0/5\nPersistent=true\n"},
            "names check 'pulse'",
        ),
        (BEAT, {"script": "beat\n"}, r"deadlines \[\], not exactly one"),
        (
            BEAT,
            {"script": SCRIPT, "config": '{"deadline_s": 60}'},
            r"deadlines \[60, 900\], not exactly one",
        ),
        (
            BEAT,
            {"timer": "OnCalendar=hourly\nPersistent=true\n"},
            "not the entry's '\\*:0/5'",
        ),
        (
            BEAT,
            {"timer": "[Timer]\nOnCalendar=*:0/5\nAccuracySec=10s\n"},
            "holds only a schedule",
        ),
        (
            BEAT,
            {"script": SCRIPT.replace("900", "60")},
            "writes the deadline 60, not the entry's 900",
        ),
    ],
)
def test_an_entry_that_cannot_be_judged_is_refused(hosts, checks, sources, message):
    with pytest.raises(RenderRefused, match=message):
        _render(hosts, checks, **sources)
