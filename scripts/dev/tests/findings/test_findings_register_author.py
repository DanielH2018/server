"""Only the operator's issues and the workflow reports reach a session as work.

Any collaborator can open a `claude`-labelled issue, and `next`, `show` and `claim` hand its
body to a session. The two loaders in `gh_calls` drop or refuse an issue another account
opened, unless a workflow opened it with the `workflow-report` label.
"""

import pytest
from _findings_fakes import FOREIGNER, make_issue
from dev.findings_lib.boundaries import FindingsTools
from dev.findings_lib.gh_calls import _load_issue, load_issues
from dev.findings_lib.issue_model import WORKFLOW_REPORT_LABEL
from lib.json_types import JsonValue


def _answering(answer):
    def gh_json(*argv, **kwargs) -> JsonValue:
        if argv[:2] == ("api", "graphql"):
            return {"data": {"repository": {}}}
        return answer

    return FindingsTools(gh_json=gh_json)


def test_the_list_keeps_the_operators_issues_and_names_the_skipped_ones(capsys):
    issues = [make_issue(1), make_issue(2, author=FOREIGNER)]
    kept = load_issues("open", _answering(issues))
    assert [i.number for i in kept] == [1]
    assert f"workflow: #2 by {FOREIGNER}" in (capsys.readouterr().err)


def test_an_issue_with_no_author_is_skipped():
    issue = make_issue(3)
    del issue["author"]
    assert load_issues("open", _answering([issue])) == []


def test_reading_one_issue_another_account_opened_is_refused():
    tools = _answering(make_issue(4, author=FOREIGNER))
    with pytest.raises(SystemExit, match=f"#4 was opened by {FOREIGNER}"):
        _load_issue(4, tools)


WORKFLOW = "app/github-actions"


def test_a_workflow_report_is_admitted_and_reads_as_high_severity():
    report = make_issue(5, labels=(WORKFLOW_REPORT_LABEL,), author=WORKFLOW)
    kept = load_issues("open", _answering([report]))
    assert [(i.number, i.severity) for i in kept] == [(5, "high")]


def test_a_workflow_issue_without_the_report_label_is_skipped():
    assert load_issues("open", _answering([make_issue(6, author=WORKFLOW)])) == []


def test_the_report_label_on_another_accounts_issue_is_refused():
    tools = _answering(make_issue(7, labels=(WORKFLOW_REPORT_LABEL,), author=FOREIGNER))
    with pytest.raises(SystemExit, match=f"#7 was opened by {FOREIGNER}"):
        _load_issue(7, tools)
