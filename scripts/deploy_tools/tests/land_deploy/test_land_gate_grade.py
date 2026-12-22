"""A landing whose health gate failed on a declared outage, or on a tag the PR never reached.

The landings run through `land.main` over `_land_fakes.py`. `gate_grade.grade` has its own
properties in test_land_gate_grade_properties.py.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_gate_grade.py
"""

import re
import subprocess
from dataclasses import replace

import pytest

from _land_fakes import MERGE_SHA, Fakes
from deploy_tools.land_lib import health_gate
from deploy_tools.land_lib.health_gate import Failure, GateResult
from deploy_tools.promote_lib.wait import WaitResult, WaitVerdict
from lib import failing_inputs
from lib.exit_codes import PROBE_UNREADABLE

PROBE = "http://airflow-scheduler.homelab.svc.cluster.local:8974/health"
STOPPED = GateResult(
    False,
    ["airflow: the alert plane FAILED the gate after a healthy rollout"],
    failures=(Failure("airflow", frozenset({PROBE})),),
)


def _verdict(out: str) -> str:
    return re.findall(r"^VERDICT: (\S+)", out, re.MULTILINE)[-1]


def _drill(message: str, **kwargs: object) -> Fakes:
    """A PR that stops airflow's scheduler, with `message` as its commit's body."""
    commit = {"messageHeadline": "Stop the scheduler", "messageBody": message}
    fakes = Fakes(
        gh_views={"commits": {"commits": [commit]}},
        derived=(["airflow"], "pr"),
        k8s_tags={MERGE_SHA: {"airflow"}},
        land_wait=[
            WaitResult(WaitVerdict.SETTLED, tags=("airflow",), moved=("airflow",))
        ],
        gate=STOPPED,
    )
    return replace(fakes, **kwargs)


def test_a_drill_pr_lands_with_a_verdict_that_names_its_declared_outage(land_run):
    rc, out, _, _, logline = land_run(
        [], _drill(f"For the drill.\n\nIntended-Outage: airflow {PROBE}")
    )
    assert (rc, _verdict(out)) == (0, "intended-outage"), out
    assert f"intended outage: airflow {PROBE}" in out
    assert "verdict=intended-outage" in logline
    assert "next=done" in out


@pytest.mark.parametrize(
    "message",
    [
        "",
        "Intended-Outage: airflow AirflowSchedulerDown",
        f"Intended-Outage: n8n {PROBE}",
    ],
    ids=["undeclared", "another-input", "another-tag"],
)
def test_a_failure_the_pr_did_not_declare_stays_unhealthy(land_run, message):
    rc, out, _, _, _ = land_run([], _drill(message))
    assert (rc, _verdict(out)) == (1, "unhealthy"), out
    assert "next=fix-and-rerun" in out


def test_commits_that_cannot_be_read_declare_nothing_and_the_verdict_says_so(land_run):
    fakes = _drill("", gh_views={"commits": {"commits": "not a list"}})
    rc, out, _, _, _ = land_run([], fakes)
    assert rc == 1
    verdict = next(line for line in out.splitlines() if line.startswith("VERDICT:"))
    assert "unhealthy" in verdict and "could not read the commits" in verdict


def test_a_declared_outage_still_leaves_a_plane_to_apply_by_hand(land_run):
    fakes = _drill(f"Intended-Outage: airflow {PROBE}", plane="rotate it")
    rc, out, _, _, _ = land_run([], fakes)
    assert (rc, _verdict(out)) == (1, "needs-manual-apply"), out
    assert f"intended outage: airflow {PROBE}" in out


def _broad(*sick: str, moved=("traefik",), widened="") -> Fakes:
    """A PR to traefik's role whose gate also covers two dependents; `sick` are unhealthy."""
    tags = ("sonarr", "traefik", "wg-easy")
    return Fakes(
        derived=(["traefik"], "pr"),
        k8s_tags={MERGE_SHA: set(tags)},
        land_wait=[
            WaitResult(WaitVerdict.SETTLED, tags=tags, moved=moved, widened=widened)
        ],
        gate=GateResult(
            False,
            [f"{t}: 0/1 ready" for t in sick],
            failures=tuple(Failure(t) for t in sick),
        ),
    )


def test_an_unhealthy_dependent_is_named_as_outside_the_diff(land_run):
    rc, out, _, _, logline = land_run([], _broad("wg-easy"))
    assert (rc, _verdict(out)) == (1, "unhealthy"), out
    assert "not reached by this PR's diff: wg-easy" in out
    assert "cause=outside-diff" in logline
    assert "next=rerun" in out


def test_a_fault_on_a_tag_the_diff_reached_keeps_the_plain_verdict(land_run):
    """The dependent beside it is still named, so its owner can be found."""
    _, out, _, _, logline = land_run([], _broad("traefik", "wg-easy"))
    assert "not reached by this PR's diff: wg-easy" in out
    assert 'cause=""' in logline or "cause= " in logline, logline
    assert "next=fix-and-rerun" in out


def test_a_widened_set_names_the_tag_without_clearing_the_pr(land_run):
    """No digest was compared, so the PR's paths are evidence and not proof."""
    fakes = _broad("wg-easy", moved=(), widened="sha-M vanished")
    _, out, _, _, logline = land_run([], fakes)
    assert "named by no path of this PR: wg-easy" in out
    assert "outside-diff" not in logline
    assert "next=fix-and-rerun" in out


@pytest.mark.parametrize(
    ("sonarr_rc", "ends"),
    [(0, (0, "intended-outage")), (PROBE_UNREADABLE, (75, "deferred"))],
    ids=["graded", "ungraded"],
)
def test_the_probes_failing_line_reaches_the_verdict_through_the_real_gate(
    land_run, sonarr_rc, ends
):
    """An ungraded tag beside the declared outage keeps the landing from ending green."""

    def run(argv, **kwargs):
        if "airflow" in argv:
            out = f"airflow: FAILED\n{failing_inputs.render([PROBE])}\n"
            return subprocess.CompletedProcess(argv, 1, out, "")
        return subprocess.CompletedProcess(argv, sonarr_rc, "", "sonarr: no answer")

    tools = health_gate.GateTools(run=run, tag_platforms=lambda tag, host_vars: {"k8s"})
    tags = ("airflow", "sonarr")
    fakes = _drill(
        f"Intended-Outage: airflow {PROBE}",
        k8s_tags={MERGE_SHA: set(tags)},
        land_wait=[WaitResult(WaitVerdict.SETTLED, tags=tags, moved=("airflow",))],
        gate=health_gate.gate(list(tags), tools=tools),
    )
    rc, out, _, _, _ = land_run([], fakes)
    assert (rc, _verdict(out)) == ends, out


def _check(platforms: set[str], docker_rc: int) -> health_gate.CheckResult:
    """airflow's check, with the cluster's probe failing on PROBE and the Pi's as given."""

    def run(argv, **kwargs):
        if "--docker" in argv:
            return subprocess.CompletedProcess(argv, docker_rc, "airflow: up", "")
        out = f"airflow: FAILED\n{failing_inputs.render([PROBE])}\n"
        return subprocess.CompletedProcess(argv, 1, out, "")

    tools = health_gate.GateTools(
        run=run, tag_platforms=lambda tag, host_vars: platforms
    )
    return health_gate.check_one("airflow", tools=tools)


def test_a_check_carries_the_inputs_the_probe_named():
    assert _check({"k8s"}, 0).inputs == {PROBE}
    assert _check({"k8s", "docker"}, 0).inputs == {PROBE}


def test_a_failure_on_the_pi_leaves_the_tag_with_no_nameable_input():
    assert _check({"k8s", "docker"}, 1).inputs == frozenset()
