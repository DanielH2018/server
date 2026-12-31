"""How `land.sh --status` reads a landing that stopped short of its verdict.

Each runs through `land._land` over the records directory the status reads.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_status_endings.py
"""

import signal
from dataclasses import replace

import pytest

from deploy_tools import land
from deploy_tools.land_lib import fresh, line
from deploy_tools.land_lib.core.landing_state import State
from deploy_tools.land_lib.ledger import Ledger
from deploy_tools.land_lib.options import Options
from deploy_tools.land_lib.outcome import Ending, Next, Verdict

from _land_fakes import PRIMARY, Fakes, build_tools
from _land_status_fakes import NOW, landing, printed
from _land_turn_fakes import OPEN


def _stop(*_args, **_kwargs):
    raise fresh.Stopped(signal.SIGTERM)


def _stopped_landing(records, fakes=None, arm=False, **stops):
    """A landing of PR 999 a SIGTERM stops at its first call of each boundary in `stops`."""
    tools, _calls = build_tools(fakes or Fakes())
    tools = replace(tools, line=line.here(records), now=lambda: NOW - 10, **stops)
    opts = Options(pr="999", primary=PRIMARY, arm_merge=arm, await_merge=arm)
    with pytest.raises(fresh.Stopped):
        land._land(opts, tools, None, ["--pr", "999"])


def _ended(tmp_path) -> list[tuple[str, str]]:
    return [(r["verdict"], r["next"]) for r in printed(tmp_path)["ended"]]


def test_a_rerun_stopped_at_its_first_read_leaves_the_earlier_ending_standing(tmp_path):
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    records = tmp_path / line.DIR_NAME
    landing(records, "999", "daniel-box", [(State.GRADING, NOW - 400)]).end(
        Verdict.UNHEALTHY, Ending(next=Next.OPERATOR)
    )
    _stopped_landing(records, arm=True, gh_json=_stop)
    assert _ended(tmp_path) == [("unhealthy", "operator")]


def test_a_rerun_stopped_once_it_read_that_its_pr_merged_needs_a_rerun(tmp_path):
    views = iter([{"state": "MERGED"}])

    def gh_json(*_args, **_kwargs):
        for view in views:
            return view
        _stop()

    _stopped_landing(tmp_path / line.DIR_NAME, arm=True, gh_json=gh_json)
    assert _ended(tmp_path) == [("aborted", "rerun")]


def test_a_stopped_landing_of_an_unmerged_pr_needs_nothing(tmp_path):
    _stopped_landing(
        tmp_path / line.DIR_NAME,
        Fakes(
            gh_views={
                "state,title,body,reviewDecision": OPEN,
                "state,mergeable,headRefOid": OPEN,
            }
        ),
        arm=True,
        await_ci=_stop,
    )
    assert _ended(tmp_path) == [("aborted", "")]


def test_a_continued_landing_stopped_at_its_first_read_ends_its_parents_record(
    tmp_path, monkeypatch
):
    records = tmp_path / line.DIR_NAME
    landing(records, "999", "daniel-box", [(State.HANDED_OFF, NOW - 60)])
    parent = Ledger(pr="999", t_start=0.0)
    monkeypatch.setenv(fresh.LEDGER_ENV, fresh.parent_ledger(parent, 0.0))
    _stopped_landing(records, arm=True, gh_json=_stop)
    assert _ended(tmp_path) == [("aborted", "")]
