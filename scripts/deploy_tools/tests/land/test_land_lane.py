"""Which lane of the line a landing stands in, from its PR's branch, milestone and files.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_lane.py
"""

import pytest

from _land_fakes import Fakes, make_landing
from deploy_tools.land_lib import lane, line
from deploy_tools.land_lib.core.landing_state import State
from dev.findings_lib.milestone import GROUP_DESCRIPTION, description_for
from test_land_status import NOW, _landing, _rows

HEAD = "a" * 40
LANE_VIEW = "headRefName,headRefOid,milestone"
SERIAL_FILE = "k8s/roles/flux/defaults/main.yml"


def _bulk(branch: str, milestone: str | None = None, files: tuple[str, ...] = ()):
    """`lane.bulk` for a PR on `branch`, filed under a milestone whose description is `milestone`."""
    view = {
        "headRefName": branch,
        "headRefOid": HEAD,
        "milestone": None if milestone is None else {"description": milestone},
    }
    fakes = Fakes(
        gh_views={
            LANE_VIEW: view,
            "files,headRefOid": {
                "files": [{"path": f} for f in files],
                "headRefOid": HEAD,
            },
        }
    )
    ln, calls = make_landing(fakes)
    return lane.bulk(ln), ln, calls


@pytest.mark.parametrize(
    ("branch", "milestone"),
    [
        pytest.param("worktree-fanout-11793", None, id="a-fanout-batch"),
        pytest.param("worktree-claude+fanout-12", None, id="an-agent-users-batch"),
        pytest.param(
            "worktree-fix-dns",
            description_for("worktree-fix-dns"),
            id="a-milestone-sessions-own-pr",
        ),
    ],
)
def test_a_pr_that_bulk_work_lands_stands_in_the_bulk_lane_is_flagged(
    branch, milestone, capsys
):
    assert _bulk(branch, milestone)[0]
    assert "stands in the bulk lane" in capsys.readouterr().out


@pytest.mark.parametrize(
    "branch",
    ["worktree-fix-dns", "claude/fanout-notes", "worktree-claude+fix-dns"],
)
def test_a_session_pr_with_no_milestone_stands_in_the_single_task_lane_is_clean(
    branch,
):
    assert not _bulk(branch)[0]


@pytest.mark.parametrize(
    "milestone",
    [
        pytest.param(
            description_for("worktree-coordinator", project=True),
            id="a-coordinators-project",
        ),
        pytest.param(GROUP_DESCRIPTION, id="a-group"),
        pytest.param("", id="one-made-by-hand"),
    ],
)
def test_a_pr_in_a_milestone_its_branch_did_not_start_stands_in_the_single_task_lane_is_clean(
    milestone,
):
    assert not _bulk("worktree-fix-dns", milestone)[0]


def test_a_serial_pr_keeps_the_single_task_lane_on_a_fanout_branch_is_clean():
    assert not _bulk("worktree-fanout-7", files=(SERIAL_FILE,))[0]


def test_a_landing_whose_pr_cannot_be_read_stands_in_the_single_task_lane_is_clean():
    ln, _ = make_landing(Fakes())
    assert not lane.bulk(ln)


def test_a_landing_decides_its_lane_once():
    _, ln, calls = _bulk("worktree-fanout-7")
    assert lane.bulk(ln)
    assert len([c for c in calls if c[0] == f"gh:{LANE_VIEW}"]) == 1


def test_the_status_ranks_a_single_task_landing_before_an_older_bulk_one_and_marks_it(
    tmp_path,
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    records = tmp_path / line.DIR.name
    for pr in ("10", "20"):
        _landing(records, pr, "daniel-box", [(State.QUEUED, NOW - 60)])
    the_line = line.here(records)
    the_line("join", "10", line.NO_HEAD, str(int((NOW - 50) * 1e9)), line.BULK)
    the_line("join", "20", line.NO_HEAD, str(int((NOW - 40) * 1e9)))
    assert [(r["pr"], r["position"], r["bulk"]) for r in _rows(tmp_path)] == [
        ("20", 1, False),
        ("10", 2, True),
    ]
