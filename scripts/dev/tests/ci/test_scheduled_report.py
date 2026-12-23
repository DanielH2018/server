import os
from datetime import UTC, datetime, timedelta

import pytest
from lib import yaml_fast
from lib.proc_testing import run
from lib.json_types import as_object, as_object_list
from lib.repo_paths import REPO as ROOT
from dev.findings_lib.issue_model import (
    Issue,
    IssueState,
    find_by_fingerprint,
    fingerprint,
)
from dev.scheduled_report import (
    REPORTS,
    WORKFLOWS,
    STALE_TABLES_TITLE,
    added_at,
    allowance,
    cron_period,
    report,
    watch_schedules,
    watch_tables,
)

REPO = "o/r"
RUN = "https://github.com/o/r/actions/runs/1"
SWEEP = REPORTS["pytest-sweep"].title
PRUNE = REPORTS["prune-artifacts"].title
CHECKS = REPORTS["pytest-sweep-checks"].title
NOW = datetime(2026, 12, 16, 12, tzinfo=UTC)


def _report(
    result: str,
    issues: list[dict],
    items=("tests/a/test_x.py",),
    name="pytest-sweep",
):
    calls = []
    report(
        REPO,
        name,
        result,
        RUN,
        list(items),
        run=lambda *args: calls.append(args),
        read=lambda *args: issues,
    )
    return calls


def test_the_first_red_sweep_opens_an_issue_naming_the_failed_modules():
    calls = _report("failure", [])
    assert [c[:2] for c in calls] == [("issue", "create")]
    body = calls[0][calls[0].index("--body") + 1]
    assert "`tests/a/test_x.py`" in body and RUN in body


def test_an_opened_issue_carries_the_labels_and_fingerprint_the_register_reads():
    argv = _report("failure", [])[0]
    labels = frozenset(argv[i + 1] for i, a in enumerate(argv) if a == "--label")
    issue = Issue(
        number=1,
        title=SWEEP,
        state=IssueState.OPEN,
        body=argv[argv.index("--body") + 1],
        labels=labels,
        author="app/github-actions",
    )
    assert "claude" in labels and issue.admitted
    assert find_by_fingerprint([issue], fingerprint(SWEEP, None)) is issue


def test_a_sweep_that_stays_red_comments_on_the_open_issue():
    calls = _report("failure", [{"number": 7, "title": SWEEP}])
    assert [c[:3] for c in calls] == [("issue", "comment", "7")]


def test_a_green_sweep_closes_the_open_issue():
    calls = _report("success", [{"number": 7, "title": SWEEP}])
    assert [c[:3] for c in calls] == [("issue", "close", "7")]


def test_an_issue_whose_title_only_contains_the_words_is_not_the_sweep_issue():
    calls = _report("success", [{"number": 9, "title": f"Re: {SWEEP} again"}])
    assert calls == []


def test_a_skipped_sweep_changes_nothing():
    calls = _report("skipped", [{"number": 7, "title": SWEEP}])
    assert calls == []


def test_a_cancelled_sweep_opens_an_issue_that_names_no_module():
    calls = _report("cancelled", [])
    assert [c[:2] for c in calls] == [("issue", "create")]
    body = calls[0][calls[0].index("--body") + 1]
    assert "cancelled" in body and "`tests/a/test_x.py`" not in body


def test_a_cancelled_canary_changes_nothing_because_a_branch_run_can_cancel_it():
    issues = [{"number": 7, "title": REPORTS["renovate-config-canary"].title}]
    assert _report("cancelled", issues, (), name="renovate-config-canary") == []


def test_red_checks_open_their_own_issue_beside_the_open_sweep_issue():
    calls = _report(
        "failure", [{"number": 7, "title": SWEEP}], (), name="pytest-sweep-checks"
    )
    assert [c[:2] for c in calls] == [("issue", "create")]
    assert calls[0][calls[0].index("--title") + 1] == CHECKS


def test_a_green_suite_closes_the_sweep_issue_and_leaves_the_checks_issue_open():
    issues = [{"number": 7, "title": SWEEP}, {"number": 8, "title": CHECKS}]
    calls = _report("success", issues)
    assert [c[:3] for c in calls] == [("issue", "close", "7")]


def test_a_red_prune_opens_its_own_issue_under_its_own_title():
    calls = _report(
        "failure", [{"number": 7, "title": SWEEP}], (), name="prune-artifacts"
    )
    assert [c[:2] for c in calls] == [("issue", "create")]
    assert calls[0][calls[0].index("--title") + 1] == PRUNE
    body = calls[0][calls[0].index("--body") + 1]
    assert "`prune-artifacts` failed on master" in body and RUN in body


def test_a_green_prune_closes_only_the_prune_issue():
    issues = [{"number": 7, "title": SWEEP}, {"number": 8, "title": PRUNE}]
    calls = _report("success", issues, (), name="prune-artifacts")
    assert [c[:3] for c in calls] == [("issue", "close", "8")]


@pytest.mark.parametrize(
    "workflow", ["renovate-config-canary", "host-test-image", "pytest-sweep-tables"]
)
def test_a_red_run_opens_an_issue_under_the_workflows_own_title(workflow):
    calls = _report("failure", [{"number": 7, "title": SWEEP}], (), name=workflow)
    assert [c[:2] for c in calls] == [("issue", "create")]
    assert calls[0][calls[0].index("--title") + 1] == REPORTS[workflow].title


def test_a_daily_cron_allows_a_day_and_a_weekly_cron_a_week():
    assert cron_period("30 9 * * *") == timedelta(days=1)
    assert cron_period("23 4 * * 1") == timedelta(days=7)


def test_a_cron_restricting_the_day_of_the_month_is_refused():
    with pytest.raises(ValueError, match="day of the month"):
        cron_period("0 0 1 * *")


@pytest.mark.parametrize("workflow", sorted(WORKFLOWS))
def test_the_allowance_reads_the_cron_github_reads(workflow):
    text = (ROOT / ".github" / "workflows" / f"{workflow}.yml").read_text()
    doc = as_object(yaml_fast.safe_load(text), workflow)
    on = as_object(next(v for k, v in doc.items() if k in ("on", True)), "on")
    schedule = as_object_list(on["schedule"], "schedule")
    shortest = min(cron_period(str(s["cron"])) for s in schedule)
    assert allowance(text) == shortest + timedelta(days=1)


def _watch(tmp_path, newest: datetime | None, issues: list[dict], text: str = ""):
    workflows = tmp_path / ".github" / "workflows"
    workflows.mkdir(parents=True)
    for workflow in WORKFLOWS:
        (workflows / f"{workflow}.yml").write_text(
            text or "on:\n  schedule:\n    - cron: '0 9 * * *'\n"
        )

    def read(*args):
        if args[:2] == ("run", "list"):
            return [{"createdAt": newest.isoformat()}] if newest else []
        return issues

    calls = []
    watch_schedules(REPO, NOW, run=lambda *a: calls.append(a), read=read, root=tmp_path)
    return calls


def test_a_workflow_whose_newest_scheduled_run_is_too_old_gets_an_issue(tmp_path):
    calls = _watch(tmp_path, NOW - timedelta(days=3), [])
    titles = {c[c.index("--title") + 1] for c in calls if c[:2] == ("issue", "create")}
    assert titles == {f"Scheduled {w} runs have stopped" for w in WORKFLOWS}


def test_a_workflow_that_ran_within_its_allowance_gets_no_issue(tmp_path):
    assert _watch(tmp_path, NOW - timedelta(hours=30), []) == []


def test_a_workflow_with_no_schedule_gets_an_issue(tmp_path):
    calls = _watch(tmp_path, NOW - timedelta(hours=1), [], text="on: push\n")
    assert len(calls) == len(WORKFLOWS)


def test_a_fresh_run_closes_the_stopped_schedule_issue(tmp_path):
    title = "Scheduled pytest-sweep runs have stopped"
    calls = _watch(tmp_path, NOW - timedelta(hours=1), [{"number": 5, "title": title}])
    assert [c[:3] for c in calls] == [("issue", "close", "5")]


def test_a_stopped_schedule_with_its_issue_open_adds_nothing(tmp_path):
    issues = [
        {"number": n, "title": f"Scheduled {w} runs have stopped"}
        for n, w in enumerate(WORKFLOWS)
    ]
    assert _watch(tmp_path, NOW - timedelta(days=3), issues) == []


def _repo_with_workflows(tmp_path, added: datetime):
    workflows = tmp_path / ".github" / "workflows"
    workflows.mkdir(parents=True)
    for workflow in WORKFLOWS:
        (workflows / f"{workflow}.yml").write_text(
            "on:\n  schedule:\n    - cron: '0 9 * * *'\n"
        )
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
        "GIT_COMMITTER_DATE": added.isoformat(),
    }
    for args in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "add"]):
        run(["git", *args], cwd=tmp_path, env=env, check=True)


def test_a_never_run_workflow_is_measured_from_the_commit_that_added_it(tmp_path):
    _repo_with_workflows(tmp_path, NOW - timedelta(hours=30))
    assert _watch_added(tmp_path) == []


def test_a_never_run_workflow_added_long_ago_gets_an_issue(tmp_path):
    _repo_with_workflows(tmp_path, NOW - timedelta(days=3))
    calls = _watch_added(tmp_path)
    assert len(calls) == len(WORKFLOWS)
    assert "since 2026-12-13" in calls[0][calls[0].index("--body") + 1]


def _watch_added(tmp_path):
    calls = []
    watch_schedules(
        REPO, NOW, run=lambda *a: calls.append(a), read=lambda *a: [], root=tmp_path
    )
    return calls


def test_a_shallow_clone_gives_no_added_time(tmp_path):
    _repo_with_workflows(tmp_path, NOW - timedelta(hours=30))
    shallow = tmp_path / "shallow"
    run(
        ["git", "clone", "-q", "--depth", "1", f"file://{tmp_path}", str(shallow)],
        check=True,
    )
    assert added_at(".github/workflows/pytest-sweep.yml", shallow) is None


def test_a_blobless_clone_still_gives_the_added_time(tmp_path):
    added = NOW - timedelta(hours=30)
    _repo_with_workflows(tmp_path, added)
    run(["git", "config", "uploadpack.allowFilter", "true"], cwd=tmp_path, check=True)
    partial = tmp_path / "partial"
    run(
        [
            "git",
            "clone",
            "-q",
            "--no-checkout",
            "--filter=blob:none",
            f"file://{tmp_path}",
            str(partial),
        ],
        check=True,
    )
    assert added_at(".github/workflows/pytest-sweep.yml", partial) == added


def _watch_tables(tmp_path, stored: datetime | None, added: datetime, issues: list):
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
        "GIT_COMMITTER_DATE": added.isoformat(),
    }
    module = tmp_path / "scripts" / "lib" / "suite_tables.py"
    module.parent.mkdir(parents=True)
    module.write_text("")
    for args in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "add"]):
        run(["git", *args], cwd=tmp_path, env=env, check=True)
    artifacts = [
        {
            "expired": False,
            "created_at": stored.isoformat(),
            "workflow_run": {
                "id": 1,
                "head_branch": "master",
                "repository_id": 7,
                "head_repository_id": 7,
            },
        }
        for stored in [stored]
        if stored
    ]

    def read(*args, **kwargs):
        return {"artifacts": artifacts} if args[0] == "api" else issues

    calls = []
    watch_tables(REPO, NOW, run=lambda *a: calls.append(a), read=read, root=tmp_path)
    return [c[:2] for c in calls]


@pytest.mark.parametrize(
    ("stored_days", "added_days", "open_issues", "calls"),
    [
        pytest.param(4, 30, [], [("issue", "create")], id="stale"),
        pytest.param(4, 30, [{"number": 5}], [], id="stale-and-already-open"),
        pytest.param(1, 30, [], [], id="fresh"),
        pytest.param(1, 30, [{"number": 5}], [("issue", "close")], id="fresh-again"),
        pytest.param(None, 30, [], [("issue", "create")], id="never-stored"),
        pytest.param(None, 1, [], [], id="not-stored-yet"),
    ],
)
def test_tables_older_than_three_days_hold_an_issue_open(
    tmp_path, stored_days, added_days, open_issues, calls
):
    found = [{**issue, "title": STALE_TABLES_TITLE} for issue in open_issues]
    stored = None if stored_days is None else NOW - timedelta(days=stored_days)

    assert (
        _watch_tables(tmp_path, stored, NOW - timedelta(days=added_days), found)
        == calls
    )
