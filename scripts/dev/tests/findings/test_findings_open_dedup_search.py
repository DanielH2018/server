"""`open` dedups by asking gh's search index for one fingerprint, not by reading the register.

A whole-register read grows with the register, and once it passed gh's timeout no session could
file a finding. `find_by_fingerprint` then drops a hit gh returns for a fingerprint quoted
anywhere but the body trailer.

A match on an open issue, or a reopen by a source that did not file the issue, keeps its body.
New detail lands as one `Re-filed by` comment, and a re-file that adds nothing posts none.

Run: uv run pytest scripts/dev/tests/findings/test_findings_open_dedup_search.py
"""

import pytest
from _findings_fakes import Fakes, open_argv
from dev import findings
from dev.findings_lib.gh_calls import FINGERPRINT_SEARCH_LIMIT, ISSUE_LIST_CAP
from dev.findings_lib.issue_model import fingerprint
from dev.findings_lib.plans import REFILED, refiled_comment

_FILE = ("--file", "a.py")
_FP = fingerprint("T", "a.py")


def _issue_lists(calls):
    return [argv for argv in calls.gh_json if argv[:2] == ["issue", "list"]]


def test_open_searches_for_the_fingerprint_and_never_fetches_the_register(
    tmp_path, make_tools
):
    tools, calls = make_tools(Fakes())
    assert findings.main(open_argv(tmp_path, *_FILE), tools) == 0

    (argv,) = _issue_lists(calls)
    assert argv[argv.index("--search") + 1] == _FP
    assert argv[argv.index("--limit") + 1] == str(FINGERPRINT_SEARCH_LIMIT)
    assert argv[argv.index("--state") + 1] == "all"
    assert str(ISSUE_LIST_CAP) not in argv, "open still reads the whole register"


def test_a_fingerprint_gh_matched_in_a_comment_dedups_nothing(
    tmp_path, issue, make_tools
):
    """Search matches comments as well as bodies; only the body trailer owns a fingerprint.

    Without `find_by_fingerprint` filtering the hits, this quote would touch #3 and the real
    finding would never be filed.
    """
    quoting = issue(3, comments=(f"same root cause as `{_FP}`",))
    tools, calls = make_tools(Fakes(issues=[quoting]))
    assert findings.main(open_argv(tmp_path, *_FILE), tools) == 0
    assert [argv[:2] for argv in calls.gh] == [["issue", "create"]]


def test_a_full_page_of_hits_owning_nothing_warns_before_filing(
    tmp_path, capsys, issue, make_tools
):
    """The one way the search returns a wrong None: the owner pushed off the page.

    A silent create there is a duplicate nobody sees, so the warning is what makes the
    page limit safe to have.
    """
    hits = [issue(n) for n in range(10, 10 + FINGERPRINT_SEARCH_LIMIT)]
    tools, calls = make_tools(Fakes(issues=hits))
    assert findings.main(open_argv(tmp_path, *_FILE), tools) == 0
    assert f"{FINGERPRINT_SEARCH_LIMIT} search hits for fingerprint {_FP}" in (
        capsys.readouterr().err
    )
    assert [argv[:2] for argv in calls.gh] == [["issue", "create"]]


def test_a_body_trailer_hit_still_dedups(tmp_path, issue, make_tools):
    """Non-vacuity: the narrowed read still finds the issue it is supposed to find."""
    owner = issue(3, fp=_FP)
    tools, calls = make_tools(Fakes(issues=[owner]))
    assert findings.main(open_argv(tmp_path, *_FILE, body="details"), tools) == 0
    assert [argv[:2] for argv in calls.gh] == [["issue", "comment"]]


def _comment_bodies(calls) -> list[str]:
    return [c[c.index("--body") + 1] for c in calls.gh if c[:2] == ["issue", "comment"]]


_STATES = pytest.mark.parametrize("state", ["OPEN", "CLOSED"])


@pytest.mark.parametrize("source", ["session", "review-2026-09-02"])
@_STATES
def test_open_cli_refile_with_new_detail_comments_and_leaves_the_body(
    tmp_path, issue, make_tools, state, source
):
    detail = "Seen again: 4 restarts since the fix."
    tools, calls = make_tools(Fakes(issues=[issue(3, state=state, fp=_FP)]))
    argv = open_argv(tmp_path, *_FILE, "--source", source, body=detail)
    assert findings.main(argv, tools) == 0
    assert not [c for c in calls.gh if c[:2] == ["issue", "edit"] and "--body" in c]
    kept = [b for b in _comment_bodies(calls) if b.startswith(REFILED)]
    assert kept == [refiled_comment(source, detail)]


@pytest.mark.parametrize(
    "refiled, earlier",
    [("details", ()), ("Seen again.", (refiled_comment("session", "Seen again."),))],
    ids=["matches-the-body", "matches-the-last-refile"],
)
@_STATES
def test_open_cli_refile_with_no_new_detail_posts_no_refile_comment(
    tmp_path, issue, make_tools, refiled, earlier, state
):
    matched = issue(3, state=state, fp=_FP, comments=earlier)
    tools, calls = make_tools(Fakes(issues=[matched]))
    assert findings.main(open_argv(tmp_path, *_FILE, body=refiled), tools) == 0
    posted = _comment_bodies(calls)
    assert len(posted) == 1 and not posted[0].startswith(REFILED)
