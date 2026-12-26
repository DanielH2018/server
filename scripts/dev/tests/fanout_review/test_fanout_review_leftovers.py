"""The review pipeline files the findings its fix round left, with no session.

The fake runner answers each `findings.py open` with the next issue number from 9, and records
each PR body `gh pr edit` writes in `run.pr_edits`.

Run: uv run pytest scripts/dev/tests/fanout_review/test_fanout_review_leftovers.py
"""

from _review_fakes import PR, _finding, _pipeline, _report
from dev.fanout_lib.account import AGENT
from dev.fanout_lib.target import SERVER_TARGET, server_target


def _run_leaving_two_findings(tmp_path, target=SERVER_TARGET):
    """A daniel-server batch whose second review leaves two findings its fix round answers."""
    first = _finding("off by one", confidence=0.9)
    left = [
        _finding("maybe off by one", severity="critical", confidence=0.6),
        _finding("unclear name", severity="medium", confidence=0.7),
    ]
    reports = [
        _report(f"Opened {PR}"),
        _report(structured={"summary": "", "findings": [first]}),
        _report(f"Fixed. {PR}"),
        _report(structured={"summary": "", "findings": left}),
        _report(f"Fixed again. {PR}"),
    ]
    pipeline, run = _pipeline(tmp_path, reports, host="daniel-server", target=target)
    pipeline.run_all()
    assert len(pipeline.record.remaining) == 2
    return run


def test_each_public_leftover_is_filed_and_named_in_the_pr_body_with_no_session(
    tmp_path,
):
    run = _run_leaving_two_findings(tmp_path)
    assert [phase for _, _, phase in run.claude][-1] == "fix"
    titles = [argv[argv.index("--title") + 1] for argv in run.opened]
    assert titles == ["maybe off by one", "unclear name"]
    severities = [argv[argv.index("--severity") + 1] for argv in run.opened]
    assert severities == ["high", "medium"]
    assert all("--review-leftover" in argv for argv in run.opened)
    assert run.opened[0][run.opened[0].index("--file") + 1] == "scripts/x.py:3"
    assert run.pr_edits == [
        "Closes #1345\n\nFiled for later: #9\nFiled for later: #10\n"
    ]


def test_an_agent_users_batch_files_no_leftover(tmp_path):
    run = _run_leaving_two_findings(tmp_path, server_target(AGENT))
    assert run.opened == [] and run.pr_edits == []
