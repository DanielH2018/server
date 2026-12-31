"""A landing whose health gate failed on a tag the PR's diff never reached.

The landings run through `land.main` over `_land_fakes.py`. `gate_grade.grade` has its own
properties in test_land_gate_grade_properties.py.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_gate_grade.py
"""

import re

import pytest

from _land_fakes import MERGE_SHA, Fakes
from deploy_tools.land_lib.health_gate import Failure, GateResult
from deploy_tools.promote_lib.wait import WaitResult, WaitVerdict


def _verdict(out: str) -> str:
    return re.findall(r"^VERDICT: (\S+)", out, re.MULTILINE)[-1]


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


@pytest.mark.parametrize(
    ("fakes", "named"),
    [
        # The dependent beside it is still named, so its owner can be found.
        (_broad("traefik", "wg-easy"), "not reached by this PR's diff: wg-easy"),
        # No digest was compared, so the PR's paths are evidence and not proof.
        (
            _broad("wg-easy", moved=(), widened="sha-M vanished"),
            "named by no path of this PR: wg-easy",
        ),
    ],
    ids=["the-diff-reached-one", "the-set-was-widened"],
)
def test_a_fault_not_proven_outside_the_diff_keeps_the_plain_verdict(
    land_run, fakes, named
):
    _, out, _, _, logline = land_run([], fakes)
    assert named in out
    assert 'cause=""' in logline or "cause= " in logline, logline
    assert "next=fix-and-rerun" in out
