"""The check list a host package installs, and the specs the render refuses rather than drop.

Run: uv run pytest scripts/renderer/tests/host/test_renderer_host_checks.py
"""

import pytest

from renderer.renderer_lib import host as host_mode
from renderer.renderer_lib.cluster import RenderRefused
from renderer.renderer_lib.host_checks import CHECK_LIST

UNITS = "/usr/lib/systemd/system"
UNIT = "ExecStart=/usr/lib/homelab/beat --config /etc/homelab/beat.json\n"
SCRIPT = "DEADLINE_S=900\nwrite_check_textfile beat 1 x $DEADLINE_S\n"


def _render(hosts, checks, *, unit=UNIT, script=SCRIPT, config="{}", when=None):
    enable = {"target": "timers.target", "when": when} if when else "timers.target"
    component = {
        "files": [
            {"src": "unit", "dst": f"{UNITS}/homelab-beat.service"},
            {"src": "timer", "dst": f"{UNITS}/homelab-beat.timer"},
            {"src": "script", "dst": "/usr/lib/homelab/beat"},
            {"src": "config", "dst": "/etc/homelab/beat.json"},
        ],
        "enable": {"homelab-beat.timer": enable},
        "checks": checks,
    }
    sources = {"unit": unit, "timer": "", "script": script, "config": config}
    root = hosts({"components": ["beat"]}, {"beat": component}, sources)
    return host_mode.render_host("daniel-pi", root)


BEAT = {"beat": {"timer": "homelab-beat.timer"}}


def _series(package) -> list[str]:
    text = package.files[CHECK_LIST][0].decode()
    return [line for line in text.splitlines() if not line.startswith("#")]


def test_the_list_carries_each_check_with_its_severity_own_rule_and_deadline(hosts):
    checks = {
        "beat": {"timer": "homelab-beat.timer", "severity": "critical"},
        "bea": {"timer": "homelab-beat.timer", "own_rule": "BeatFailed"},
    }
    assert _series(_render(hosts, checks)) == [
        'homelab_check_expected_deadline_seconds{check="bea",severity="warning",'
        'own_rule="BeatFailed"} 900',
        'homelab_check_expected_deadline_seconds{check="beat",severity="critical"} 900',
    ]


@pytest.mark.parametrize(
    "sources",
    [
        {"script": "DEADLINE_S = 700  \n".replace("  \n", "\n") + "CHECK = 'beat'\n"},
        {"script": "# beat\n", "config": '{"deadline_s": 700}'},
        {
            "script": "",
            "unit": "ExecStartPost=/bin/bash -c 'write_check_textfile beat 1 "
            '"$(date +%%s)" 700\'\n',
        },
    ],
    ids=["python", "json-config", "unit"],
)
def test_the_deadline_is_read_wherever_a_producer_holds_it(hosts, sources):
    assert _series(_render(hosts, BEAT, **sources)) == [
        'homelab_check_expected_deadline_seconds{check="beat",severity="warning"} 700'
    ]


def test_a_check_whose_timer_the_host_does_not_enable_is_not_expected(hosts):
    assert CHECK_LIST not in _render(hosts, BEAT, when="1 > 2").files


@pytest.mark.parametrize(
    ("checks", "sources", "message"),
    [
        ({"beat": {"timer": "homelab-typo.timer"}}, {}, "enable map does not hold"),
        ({"beat": "homelab-beat.timer"}, {}, "is not a check name mapped"),
        (
            {"beat": {"timer": "homelab-beat.timer", "severity": "info"}},
            {},
            "is not a check name mapped",
        ),
        ({"pulse": {"timer": "homelab-beat.timer"}}, {}, "names check 'pulse'"),
        (BEAT, {"script": "beat\n"}, r"deadlines \[\], not exactly one"),
        (
            BEAT,
            {"script": SCRIPT, "config": '{"deadline_s": 60}'},
            r"deadlines \[60, 900\], not exactly one",
        ),
    ],
)
def test_an_entry_that_cannot_be_judged_is_refused(hosts, checks, sources, message):
    with pytest.raises(RenderRefused, match=message):
        _render(hosts, checks, **sources)
