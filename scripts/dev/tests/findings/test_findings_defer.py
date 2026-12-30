"""A not-before date: `defer` sets it, `open --not-before` files with it, `next`
shows it, and it expires by comparison rather than by anyone clearing it.

The date is the Not Before issue field.

`main(...)` reads the real clock, so the end-to-end cases use dates far enough either side of
today that the verdict cannot flip: 2099 is still deferred, 2000 is long past.

Run: uv run pytest scripts/dev/tests/findings/test_findings_defer.py
"""

import json
import subprocess

from _findings_fakes import Fakes, facts, make_issue, open_argv

from dev import findings


def _deferred(number, day, **kwargs):
    return {**make_issue(number, **kwargs), "fields": {"Not Before": day}}


def _field_writes(calls) -> list[str]:
    return [
        c[3]
        for c in calls.gh_json
        if c[:2] == ["api", "graphql"] and "setIssueFieldValue" in c[3]
    ]


def test_defer_cli_sets_the_field_and_comments(capsys, make_tools):
    tools, calls = make_tools(Fakes(view=make_issue(1288)))
    assert findings.main(["defer", "1288", "--until", "2026-09-12"], tools) == 0
    [write] = _field_writes(calls)
    assert '"I_1288"' in write and 'dateValue: "2026-09-12"' in write
    assert [c[:2] for c in calls.gh] == [["issue", "comment"]]
    assert "#1288 deferred until 2026-09-12" in capsys.readouterr().out


def test_defer_cli_clear_deletes_the_field(make_tools):
    tools, calls = make_tools(Fakes(view=_deferred(1288, "2099-01-01")))
    assert findings.main(["defer", "1288", "--clear"], tools) == 0
    [write] = _field_writes(calls)
    assert "delete: true" in write


def test_defer_cli_dry_run_writes_neither_the_field_nor_the_comment(make_tools):
    tools, calls = make_tools(Fakes(view=make_issue(1288)))
    argv = ["defer", "1288", "--until", "2026-12-01", "--dry-run"]
    assert findings.main(argv, tools) == 0
    assert _field_writes(calls) == calls.gh == []


def test_open_cli_sets_the_type_and_every_field_on_the_new_issue(tmp_path, make_tools):
    tools, calls = make_tools()
    argv = open_argv(tmp_path, "--domain", "network", "--not-before", "2026-09-12")
    assert findings.main(argv, tools) == 0
    [write] = _field_writes(calls)
    assert 'issueTypeId: "IT_Gap"' in write
    assert '"o_Low"' in write and '"o_network"' in write
    assert 'dateValue: "2026-09-12"' in write


def test_next_offers_nothing_when_the_field_read_is_refused(capsys, make_tools):
    """A failed field read must not read as "nothing is deferred" and offer #1288."""
    refused = subprocess.CalledProcessError(1, "gh", stderr="API rate limit exceeded")
    tools, _ = make_tools(
        Fakes(
            issues=[_deferred(1288, "2099-01-01")],
            json_errors={"api graphql": refused},
            worktree_facts=facts(),
        )
    )
    assert findings.main(["next"], tools) == 1
    assert "#1288" not in capsys.readouterr().out


def test_next_counts_the_waiting_issues_and_names_the_flag_that_lists_them(
    capsys, make_tools
):
    tools, _ = make_tools(
        Fakes(
            issues=[_deferred(1288, "2099-01-01"), make_issue(1140, title="free")],
            worktree_facts=facts(),
        )
    )
    assert findings.main(["next"], tools) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "1 waiting (1 deferred); --waiting to list"
    assert "#1288" not in out


def test_next_lists_the_waiting_issues_when_nothing_is_free(capsys, make_tools):
    tools, _ = make_tools(
        Fakes(issues=[_deferred(1288, "2099-01-01")], worktree_facts=facts())
    )
    assert findings.main(["next"], tools) == 0
    out = capsys.readouterr().out
    assert "deferred: #1288 until 2099-01-01" in out
    assert "check whether the reason still holds" in out


def test_next_offers_an_issue_whose_date_has_passed(capsys, make_tools):
    tools, _ = make_tools(
        Fakes(issues=[_deferred(1288, "2000-01-01")], worktree_facts=facts())
    )
    assert findings.main(["next"], tools) == 0
    out = capsys.readouterr().out
    assert "#1288" in out
    assert "deferred" not in out


def test_next_json_keeps_the_array_free_and_notes_the_deferral_on_stderr(
    capsys, make_tools
):
    """The array is what `issue-fanout` claims; a deferred row inside it would be claimed."""
    tools, _ = make_tools(
        Fakes(
            issues=[_deferred(1288, "2099-01-01"), make_issue(1140)],
            worktree_facts=facts(),
        )
    )
    assert findings.main(["next", "--json", "--waiting"], tools) == 0
    captured = capsys.readouterr()
    assert [r["number"] for r in json.loads(captured.out)] == [1140]
    assert "deferred: #1288 until 2099-01-01" in captured.err
