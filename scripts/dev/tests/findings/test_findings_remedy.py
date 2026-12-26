"""`remedy <n>`: records a ruled remedy and removes the `no-vetted-remediation` label.

Run: uv run pytest scripts/dev/tests/findings/test_findings_remedy.py
"""

import pytest
from _findings_fakes import Fakes, make_issue, typed

from dev import findings
from dev.fanout_lib.brief import operator_comments
from dev.findings_lib.plans import ClaimRefused, plan_remedy

_LABEL = "no-vetted-remediation"


def test_remedy_refuses_a_blank_ruling():
    """It would remove the label and leave a fan-out batch to invent the fix."""
    with pytest.raises(ClaimRefused, match="empty"):
        plan_remedy(typed(make_issue(9116, labels=[_LABEL])), " \n")


def test_the_remedy_comment_reaches_a_fanout_brief():
    """The session that picks the issue up has to read what the operator ruled."""
    plans = plan_remedy(typed(make_issue(9116, labels=[_LABEL])), "Cap the retries.")
    issue = typed(make_issue(9116, comments=[plans[0][-1]]))
    assert [c.body for c in operator_comments(issue)] == [plans[0][-1]]


def test_remedy_cli_posts_the_remedy_before_removing_the_label(
    tmp_path, capsys, make_tools
):
    """A rerun refuses once the label is gone, so a comment that failed after it is lost."""
    body = tmp_path / "remedy.md"
    body.write_text("Cap the retries.\n")
    tools, calls = make_tools(Fakes(view=make_issue(9116, labels=[_LABEL])))
    assert findings.main(["remedy", "9116", "--body-file", str(body)], tools) == 0
    assert calls.gh == [
        ["issue", "comment", "9116", "--body", "Vetted remedy: Cap the retries."],
        ["issue", "edit", "9116", "--remove-label", _LABEL],
    ]
    assert "#9116 remedy recorded" in capsys.readouterr().out
