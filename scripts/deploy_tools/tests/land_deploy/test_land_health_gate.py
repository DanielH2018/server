"""`health_gate.gate` over a faked probe: which tags fail it, and what it prints of the rest.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_health_gate.py
"""

import subprocess
import threading

from deploy_tools.land_lib import health_gate
from lib import failing_inputs
from lib.exit_codes import PROBE_NOT_APPLICABLE, PROBE_ROLLING

ANSWERS = {
    "sonarr": (0, "all 1 workload healthy"),
    "bazarr": (0, "all 1 workload healthy"),
    "netpol-baseline": (PROBE_NOT_APPLICABLE, "no rollout-checkable workload"),
    "radarr": (1, "0/1 ready"),
    "loki": (PROBE_ROLLING, "0/1 ready"),
}


def _probe(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
    tag = argv[-1]
    if tag == "traefik":
        raise subprocess.TimeoutExpired(argv, health_gate.PROBE_TIMEOUT_S)
    rc, line = ANSWERS[tag]
    return subprocess.CompletedProcess(argv, rc, f"{tag}: {line}\n", "")


def test_only_an_unhealthy_or_timed_out_tag_fails_the_gate_and_is_named():
    """The rest are only counted, so a broad landing's log stays short."""
    tools = health_gate.GateTools(run=_probe)
    result = health_gate.gate([*ANSWERS, "traefik"], tools=tools)
    assert not result.settled and not result.unreadable
    assert [(f.tag, f.rolling) for f in result.failures] == [
        ("radarr", False),
        ("loki", True),
        ("traefik", False),
    ]
    count, *named = result.lines
    assert "2 healthy" in count and "1 skipped" in count
    assert named == [
        "radarr: 0/1 ready",
        "loki: 0/1 ready",
        f"traefik: probe.py health timed out after {health_gate.PROBE_TIMEOUT_S}s",
    ]


def test_the_inputs_probe_names_print_as_a_failing_line():
    def run(argv, **_):
        out = f"airflow: FAILED\n{failing_inputs.render(['PVCFull', 'http://a'])}\n"
        return subprocess.CompletedProcess(argv, 1, out, "")

    result = health_gate.gate(["airflow"], tools=health_gate.GateTools(run=run))
    assert result.lines[-1] == "airflow: failing: PVCFull, http://a"


def test_a_gate_with_no_failing_tag_settles():
    """A landing whose every tag is suspended asks about none."""
    tools = health_gate.GateTools(run=_probe)
    assert health_gate.gate([], tools=tools).settled
    assert health_gate.gate(["sonarr", "netpol-baseline"], tools=tools).settled


def test_the_report_keeps_the_order_asked_for_while_probes_overlap():
    """The first probe answers only after the second one started, and still reports first."""
    second_started = threading.Event()

    def run(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        tag = argv[-1]
        if tag == "radarr":
            assert second_started.wait(10), "the second probe waited for the first"
        else:
            second_started.set()
        return subprocess.CompletedProcess(argv, 1, f"{tag}: 0/1 ready\n", "")

    result = health_gate.gate(["radarr", "loki"], health_gate.GateTools(run=run))
    assert result.lines[1:] == ["radarr: 0/1 ready", "loki: 0/1 ready"]
