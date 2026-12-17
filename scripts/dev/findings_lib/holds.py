"""The asks behind `operator-assist` holds, as `next --asks` prints them.

`issue_model.Issue.hold` says which hold an issue carries; `plans.plan_hold` posts the ask as
an `Operator ask:` comment. This module reads the ask back and lays out the lines a
coordinator copies into its `asks:` block for the operator.
"""

from dev.findings_lib.issue_model import (
    OPERATOR_ASSIST,
    Issue,
    _one_line,
    ordered_comments,
    sort_key,
)

ASK_PREFIX = "Operator ask:"


def operator_ask(issue: Issue) -> str | None:
    """The newest `Operator ask:` comment's ask on ``issue``, cut to one line, or None.

    Only a comment the operator's account wrote counts, as for a claim: `assist --ask` posts
    through it, and anyone else's comment could put words in the operator's queue.
    """
    for c in reversed(ordered_comments(issue.comments)):
        if c.by_operator and c.body.startswith(ASK_PREFIX):
            ask = c.body.removeprefix(ASK_PREFIX).split("\n\n", 1)[0]
            return _one_line(ask).strip()
    return None


def ask_lines(issues: list[Issue], rows: list[dict]) -> list[str]:
    """One line per `operator-assist` issue among ``rows``, best first: its ask, then its title.

    Args:
        issues: the issues ``rows`` came from, which carry the comments.
        rows: `issue_model.issue_rows` output.
    """
    by_number = {i.number: i for i in issues}
    lines = []
    for r in sorted(rows, key=sort_key):
        if r["hold"] != OPERATOR_ASSIST:
            continue
        ask = operator_ask(by_number[r["number"]]) or "(no ask recorded)"
        lines.append(f"ask: #{r['number']} {ask}  [{r['title']}]")
    return lines
