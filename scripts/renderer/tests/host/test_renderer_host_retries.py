"""A host package whose timer or hook pages on one failure does not render.

Run: uv run pytest scripts/renderer/tests/host/test_renderer_host_retries.py
"""

import pytest
from _helpers import REPO

from renderer.renderer_lib import host as host_mode
from renderer.renderer_lib.cluster import RenderRefused

UNITS = "/usr/lib/systemd/system"
JOB = "homelab-job.service"
RERUN = "Type=oneshot\nX-HomelabRerun=yes\n"
ALERT = "OnFailure=homelab-alert@%n.service\n"
CHECK = "write_listed_check job 1 x\n"
LIB = "/usr/lib/homelab/homelab-check-lib.sh"
LIB_SOURCE = REPO / "hosts/components/check-lib/files/homelab-check-lib.sh"


def _render(
    hosts,
    *,
    unit: str = "",
    script: str = "true\n",
    schedule: str = "*-*-* 04:00:00",
    severity: str | None = None,
    timed: bool = True,
    library: bool = False,
    **reasons: dict[str, str],
):
    """daniel-pi0's package with one job; `severity` lists a timed one as a check too."""
    timer = f"OnCalendar={schedule}\n"
    component = {
        "files": [
            {"src": "unit", "dst": f"{UNITS}/{JOB}"},
            {"src": "timer.j2", "dst": f"{UNITS}/homelab-job.timer"},
            {"src": "script", "dst": "/usr/lib/homelab/job"},
        ],
        "enable": {"homelab-job.timer": "timers.target"} if timed else {},
        **reasons,
    }
    if severity:
        component["checks"] = {
            "job": {
                "timer": "homelab-job.timer",
                "about": "Runs. Down means it `stopped`.",
                "on_calendar": schedule,
                "severity": severity,
            }
        }
        timer = 'OnCalendar={{ checks["job"].on_calendar }}\nPersistent=true\n'
    sources = {
        "unit": f"{unit}ExecStart=/usr/lib/homelab/job\n",
        "timer.j2": timer,
        "script": script,
    }
    if library:
        component["files"].append({"src": "lib", "dst": LIB})
        sources["lib"] = LIB_SOURCE.read_text()
        sources["unit"] += f"ExecStartPost=/bin/bash -c 'source {LIB}'\n"
    root = hosts({"components": ["job"]}, {"job": component}, sources)
    return host_mode.render_host("daniel-pi0", root)


@pytest.mark.parametrize(
    "job",
    [
        pytest.param({"unit": RERUN}, id="timed-oneshot-the-check-runs-again"),
        pytest.param({"unit": "Restart=on-failure\n"}, id="restart-with-no-hook"),
        pytest.param(
            {"unit": f"{ALERT}Restart=on-failure\nRestartMode=direct\n"},
            id="restart-that-holds-the-hook-back",
        ),
        pytest.param({"script": 'recheck_if_down "$STATUS"\n'}, id="bash-recheck"),
        pytest.param({"script": "recheck_if_down(read, up)\n"}, id="python-recheck"),
        pytest.param({"script": 'finish_check job "$SUCCESS"\n'}, id="bash-finish"),
        pytest.param({"schedule": "*:0/15"}, id="next-run-beats-the-warning"),
        pytest.param(
            {"schedule": "*:0/5", "script": CHECK, "severity": "warning"},
            id="frequent-warning-check",
        ),
        pytest.param(
            {"unit": RERUN, "timed": False},
            id="untimed-oneshot-the-check-runs-again",
        ),
        pytest.param({"unit": "Type=simple\n", "timed": False}, id="daemon"),
        pytest.param(
            {"unit": ALERT, "one_failure_pages": {JOB: "why"}}, id="named-exception"
        ),
    ],
)
def test_a_job_with_a_second_reading_is_clean(hosts, job):
    assert f"{UNITS}/{JOB}" in _render(hosts, **job).files


@pytest.mark.parametrize(
    "job",
    [
        pytest.param({}, id="daily"),
        pytest.param({"unit": ALERT, "schedule": "*:0/5"}, id="alert-hook"),
        pytest.param({"unit": f"{ALERT}Restart=on-failure\n"}, id="hook-each-restart"),
        pytest.param({"schedule": "*:0/20"}, id="next-run-after-the-warning"),
        pytest.param(
            {"schedule": "*:0/5", "script": CHECK, "severity": "critical"},
            id="frequent-critical-check",
        ),
        pytest.param(
            {
                "unit": "Environment=HOMELAB_RECHECK=1\n",
                "script": 'recheck_if_down "$STATUS"\n',
            },
            id="recheck-turned-off",
        ),
        pytest.param({"script": "recheck_if_down() {\n"}, id="definition-only"),
        pytest.param(
            {"script": 'CHECK_ONCE=1 finish_check job "$SUCCESS"\n'}, id="finish-once"
        ),
        pytest.param({"library": True}, id="the-library-itself"),
        pytest.param({"unit": "Type=oneshot\n", "timed": False}, id="untimed-oneshot"),
        pytest.param(
            {"unit": f"{ALERT}{RERUN}"}, id="hooked-job-the-check-leaves-alone"
        ),
    ],
)
def test_a_job_that_pages_on_one_failure_is_flagged(hosts, job):
    with pytest.raises(RenderRefused, match=f"{JOB} pages on one failure"):
        _render(hosts, **job)


def test_a_reason_the_job_does_not_need_is_flagged(hosts):
    with pytest.raises(RenderRefused, match=f"{JOB} needs no one_failure_pages reason"):
        _render(hosts, unit=RERUN, one_failure_pages={JOB: "why"})


def test_a_reason_with_no_text_is_flagged(hosts):
    with pytest.raises(RenderRefused, match="not a map of service names to reasons"):
        _render(hosts, one_failure_pages={JOB: ""})
