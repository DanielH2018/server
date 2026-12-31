"""findings.py's model, its touch and close plans, and the list CLI over them.

Run: uv run pytest scripts/dev/tests/findings/test_findings.py
"""

import re
import shlex

import pytest
from _findings_fakes import Fakes, operator_comment, typed
from dev import findings
from dev.findings_lib.command_table import SUBCOMMANDS, build_parser
from dev.findings_lib.gh_calls import ISSUE_LIST_CAP, load_issues
from dev.findings_lib.cited_refs import cited_paths
from dev.findings_lib.issue_model import (
    LABELS,
    PR_REPO,
    claim_comment,
    find_by_fingerprint,
    fingerprint,
    issue_rows,
    settled_reason,
    sort_key,
    trailer,
)
from dev.findings_lib.plans import plan_close, plan_touch


@pytest.mark.parametrize(
    ("one", "other", "same"),
    [
        (("Skips a role", "a/probe.py:120"), ("Skips a role", "a/probe.py:131-140"), 1),
        (("Probe skips a role!", "x.py"), ("probe  skips A role", "x.py"), 1),
        (("t", None), ("t", ""), 1),
        (("t", "a.py"), ("t", "b.py"), 0),
    ],
    ids=["another-line", "case-and-punctuation", "no-file", "another-file"],
)
def test_fingerprint_is_shared_by_every_spelling_of_one_finding(one, other, same):
    assert (fingerprint(*one) == fingerprint(*other)) == bool(same)
    assert len(fingerprint(*one)) == 12


def test_find_by_fingerprint_matches_the_trailer_only(issue):
    hit = issue(3, fp="abc123def456")
    miss = issue(4)
    miss["body"] = "mentions abc123def456 in prose"
    found = find_by_fingerprint([typed(miss), typed(hit)], "abc123def456")
    assert found is not None, "the fingerprinted issue was not matched at all"
    assert found.number == 3
    assert find_by_fingerprint([typed(miss)], "abc123def456") is None


def test_issue_rows_marks_the_third_sighting_escalated_without_a_label(issue):
    twice = issue(1, comments=("Re-observed by a", "Re-observed by b"))
    once = issue(2, labels=("escalated",), comments=("Re-observed by a", "unrelated"))
    rows = {r["number"]: r for r in issue_rows([typed(twice), typed(once)])}
    assert rows[1]["escalated"] is True
    assert rows[2]["escalated"] is False


def test_sort_key_puts_escalated_high_before_plain_high_before_medium(issue):
    seen_thrice = ("Re-observed by a", "Re-observed by b")
    rows = issue_rows(
        [
            typed({**issue(1), "fields": {"Severity": "Medium"}}),
            typed({**issue(2), "fields": {"Severity": "High"}}),
            typed({**issue(3, comments=seen_thrice), "fields": {"Severity": "High"}}),
            typed(issue(4)),
        ]
    )
    assert [r["number"] for r in sorted(rows, key=sort_key)] == [3, 2, 1, 4]


def test_list_marks_only_what_withholds_an_issue(capsys, issue, make_tools):
    """`list` is where an operator sees that an issue is reserved, waiting or being worked."""

    def blocked(number, state):
        blocker = {
            "number": 9,
            "state": state,
            "url": f"https://github.com/{PR_REPO}/issues/9",
        }
        return {**issue(number), "blockedBy": {"nodes": [blocker]}}

    markers = {
        "#1": (issue(1, labels=("operator-only",)), ["operator-only"]),
        "#2": (issue(2, comments=[claim_comment("wt", "t")]), ["claimed:wt"]),
        "#3": (blocked(3, "OPEN"), ["blocked by #9"]),
        "#4": (blocked(4, "CLOSED"), []),
        "#5": (
            {**issue(5), "fields": {"Not Before": "2099-01-01"}},
            ["deferred until 2099-01-01"],
        ),
        "#6": ({**issue(6), "fields": {"Not Before": "2000-01-01"}}, []),
        "#7": (issue(7), []),
    }
    tools, _ = make_tools(Fakes(issues=[row for row, _ in markers.values()]))
    assert findings.main(["list"], tools) == 0
    rows = capsys.readouterr().out.splitlines()[1:]
    assert {row.split()[0]: re.findall(r"\[(.*?)\]", row) for row in rows} == {
        number: marks for number, (_, marks) in markers.items()
    }


def test_list_reads_only_the_open_register(make_tools):
    """`--state closed` was retired: past findings are `history`'s search, not this read."""
    tools, calls = make_tools()
    findings.main(["list"], tools)
    argv = calls.gh_json[0]
    assert argv[argv.index("--state") + 1] == "open"
    assert "--label" not in argv and "--search" not in argv


def test_dry_run_is_accepted_before_the_subcommand(make_tools):
    tools, calls = make_tools()
    assert findings.main(["--dry-run", "sync-labels"], tools) == 0
    assert not calls.gh


def test_touch_names_the_sighting_this_run_makes(issue):
    # fact: .claude/skills/homelab-review/SKILL.md#2. Prime from memory FIRST (the signal-booster — do this before dispatching)
    seen_three_times = issue(
        1, comments=("Re-observed by a", "Re-observed by b", "Re-observed by c")
    )
    plans = plan_touch(typed(seen_three_times), "d")
    assert "sighting 5" in plans[0][-1]


def test_touch_with_detail_leaves_a_body_another_source_filed(issue):
    seen = typed(issue(1, fp="0123456789ab"))
    plans = plan_touch(seen, "backprop", "5 landings since 2026-12-04")
    assert [p[:2] for p in plans] == [["issue", "comment"]]


def test_touch_cli_body_file_refreshes_the_detail(tmp_path, capsys, issue, make_tools):
    detail = tmp_path / "detail.md"
    detail.write_text("3 episodes this week")
    tools, calls = make_tools(Fakes(view=issue(12, fp="0123456789ab")))
    argv = ["touch", "12", "--source", "review-2026-08-15", "--body-file", str(detail)]
    assert findings.main(argv, tools) == 0
    edit, note = calls.gh
    assert edit[:3] == ["issue", "edit", "12"]
    assert edit[-1].startswith("3 episodes this week\n\n---\nFingerprint: ")
    assert note[:3] == ["issue", "comment", "12"]
    assert note[-1].startswith("Re-observed by review-2026-08-15 (sighting 2).")
    assert "#12 touched" in capsys.readouterr().out


def test_touch_refuses_a_closed_issue(capsys, issue, make_tools):
    closed = issue(12, state="CLOSED", labels=("refuted",))
    tools, calls = make_tools(Fakes(view=closed))
    assert findings.main(["touch", "12"], tools) == 3
    assert "closed (refuted)" in capsys.readouterr().err
    assert not calls.gh


@pytest.mark.parametrize("outcome", ["refuted", "accepted"])
def test_close_as_settled_adds_the_label_then_closes_with_the_reason(outcome):
    edit, close = plan_close(
        5, outcome=outcome, is_open=True, reason="disabled by design"
    )
    assert edit == ["issue", "edit", "5", "--add-label", outcome]
    assert close[:3] == ["issue", "close", "5"]
    assert close[close.index("--reason") + 1] == "not planned"
    comment = close[close.index("--comment") + 1]
    assert comment == f"{outcome.capitalize()}: disabled by design"


def test_settling_a_closed_issue_records_the_reason_in_a_comment(issue, make_tools):
    """GitHub drops the comment of a close on an issue that is already closed."""
    closed = issue(5, state="CLOSED")
    tools, calls = make_tools(Fakes(view=closed))
    argv = ["close", "5", "--refuted", "--reason", "disabled by design"]
    assert findings.main(argv, tools) == 0
    assert calls.gh[-1] == [
        "issue",
        "comment",
        "5",
        "--body",
        "Refuted: disabled by design",
    ]


def test_a_fingerprint_two_issues_carry_names_the_open_one_then_the_oldest(issue):
    def carry(number, state):
        return typed(issue(number, state=state, fp="0123456789ab"))

    copy, original = carry(2903, "CLOSED"), carry(2902, "CLOSED")
    assert find_by_fingerprint([copy, original], "0123456789ab") is original
    reopened = carry(2950, "OPEN")
    assert find_by_fingerprint([copy, original, reopened], "0123456789ab") is reopened


def test_every_example_a_usage_error_prints_parses():
    """The brackets around an optional argument are notation, so they come off first."""
    parser = build_parser("")
    for command in SUBCOMMANDS:
        if command.example:
            words = shlex.split(command.example.replace("[", "").replace("]", ""))
            parser.parse_args(words[words.index("scripts/dev/findings.py") + 1 :])


def test_settled_reason_takes_the_newest_ruling_by_createdat_not_list_order(issue):
    one = issue(
        5,
        comments=(
            operator_comment(
                "Accepted: the newer ruling", createdAt="2026-01-02T00:00:00Z"
            ),
            operator_comment(
                "Refuted: the older ruling", createdAt="2026-01-01T00:00:00Z"
            ),
        ),
    )
    assert settled_reason(typed(one)) == "the newer ruling"


def test_settled_reason_is_none_without_a_ruling_comment(issue):
    one = issue(
        5, comments=("Fixed by PR #700.", "prose mentioning Accepted: mid-line")
    )
    assert settled_reason(typed(one)) is None


@pytest.mark.parametrize("flag", ["--refuted", "--accepted"])
def test_close_as_settled_without_a_reason_is_rejected_before_any_write(
    flag, make_tools
):
    tools, calls = make_tools()
    assert findings.main(["close", "5", flag], tools) == 64
    assert calls.none()


def test_close_fixed_on_another_register_names_the_pr_with_its_repo(make_tools, issue):
    """GitHub resolves a bare `#N` against the issue's own repo, so on the dotfiles
    register a bare `#8879` links dotfiles PR 8879 rather than the server PR."""
    tools, calls = make_tools(Fakes(view=issue(1395)))
    argv = ["close", "1395", "--fixed", "--pr", "8879"]
    assert findings.main([*argv, "--repo", "DanielH2018/dotfiles"], tools) == 0
    (close,) = [c for c in calls.gh if c[:2] == ["issue", "close"]]
    text = close[close.index("--comment") + 1]
    assert text == "Fixed by PR DanielH2018/server#8879."


def test_close_accepted_creates_the_label_before_it_applies_it(
    capsys, make_tools, issue
):
    """`gh issue edit --add-label` fails on a label the repo lacks, and `accepted` is new."""
    tools, calls = make_tools(Fakes(labels=set(LABELS) - {"accepted"}, view=issue(5)))
    argv = ["close", "5", "--accepted", "--reason", "the operator ruled"]
    assert findings.main(argv, tools) == 0
    assert calls.gh[0][:3] == ["label", "create", "accepted"]
    assert calls.gh[1] == ["issue", "edit", "5", "--add-label", "accepted"]
    assert "#5 closed as accepted" in capsys.readouterr().out


def test_find_by_fingerprint_matches_a_crlf_body(issue):
    raw = issue(7, fp="abc123def456")
    crlf = typed({**raw, "body": raw["body"].replace("\n", "\r\n")})
    assert find_by_fingerprint([crlf], "abc123def456") is crlf
    assert find_by_fingerprint([crlf], "0123456789ab") is None


def test_main_requires_the_tools_seam():
    """A default boundary would shell out to the real `gh` from a unit test."""
    with pytest.raises(TypeError):
        findings.main(["list"])  # pyright: ignore[reportCallIssue]


def test_help_carries_the_docstring_summary(capsys, make_tools):
    """`--help` once printed the blank line after the summary as its description."""
    tools, _ = make_tools()
    with pytest.raises(SystemExit):
        findings.main(["--help"], tools)
    plain = " ".join(re.sub(r"\x1b\[[0-9;]*m", "", capsys.readouterr().out).split())
    assert "close Claude's unfixed findings as GitHub Issues" in plain


# The fan-out's file-level collision check groups by these.
def test_cited_paths_finds_files_and_drops_line_numbers_directories_and_hosts():
    body = (
        f"see `{'scripts/diagnostics/probe_lib/alerts.py'}:42`, `k8s/roles/monitor-bridge/`, "
        "`.claude/hooks/block-footguns.py`, docs.local.example.com/reference/services.md, "
        "https://github.com/DanielH2018/server/issues/1790, and/or 1.5x"
    )
    assert cited_paths(body) == [
        ".claude/hooks/block-footguns.py",
        "scripts/diagnostics/probe_lib/alerts.py",
    ]


CI_YML = ".github/workflows/ci.yml"
TRACKED = frozenset(
    {
        CI_YML,
        "k8s/roles/sonarr/defaults/main.yml",
        "k8s/roles/radarr/defaults/main.yml",
    }
)


@pytest.mark.parametrize(
    ("body", "cited"),
    [
        ("`ci.yml` runs the job twice", [CI_YML]),
        ("see `ci.yml:48`", [CI_YML]),
        ("the default in `main.yml` is wrong", []),
        ("`args.limit` is unset in `v1.2`; `new_check.py` would hold it", []),
        ("ci.yml and `yamllint ci.yml` both name it", []),
    ],
    ids=["unique", "with-a-line", "shared", "untracked", "not-alone-in-a-code-span"],
)
def test_cited_paths_resolves_a_bare_filename_one_tracked_file_has(body, cited):
    assert cited_paths(body, TRACKED) == cited


def test_cited_paths_ignores_the_trailer_findings_py_writes():
    body = "fix `scripts/dev/fanout_place.py`" + trailer("c0a05de5f0e9", "session")
    assert cited_paths(body) == ["scripts/dev/fanout_place.py"]
    assert cited_paths("nothing" + trailer("c0a05de5f0e9", "review")) == []


def test_cited_paths_skips_a_span_quoting_program_output():
    # A body with one real citation, then a quoted session banner line.
    body = (
        "Edit `.claude/hooks/session-health.py`. Example: "
        "`• fix7828 — .claude/settings.json, .claude/skills/deploy/SKILL.md, …, +88 more`.\n"
        "paths were `['scripts/dev/a.py', 'scripts/dev/b.py']`"
    )
    assert cited_paths(body) == [".claude/hooks/session-health.py"]


def test_cited_paths_keeps_a_span_with_one_path_or_without_commas():
    body = (
        "`scripts/dev/a.py`, `scripts/dev/b.py, line 3` and "
        "`uv run pytest scripts/dev/c.py scripts/dev/d.py`"
    )
    assert cited_paths(body) == [
        "scripts/dev/a.py",
        "scripts/dev/b.py",
        "scripts/dev/c.py",
        "scripts/dev/d.py",
    ]


def test_load_issues_warns_when_gh_returns_exactly_its_list_cap(
    issue, make_tools, capsys
):
    """gh truncates silently at --limit, so a cut there hides open findings from `next`."""
    tools, _ = make_tools(Fakes(issues=[issue(n) for n in range(ISSUE_LIST_CAP)]))
    assert len(load_issues(tools)) == ISSUE_LIST_CAP
    assert "list cap" in capsys.readouterr().err


def test_the_list_cap_does_not_sit_above_the_ceiling_gh_enforces_itself():
    """gh's search stops at 1000, so under a higher cap a cut export or search never warns."""
    assert ISSUE_LIST_CAP <= 1000


def test_close_fixed_on_another_register_with_its_own_pr_stays_bare(make_tools, issue):
    tools, calls = make_tools(Fakes(view=issue(1395)))
    register = "DanielH2018/dotfiles"
    argv = ["close", "1395", "--fixed", "--pr", "1400", "--repo", register]
    assert findings.main([*argv, "--pr-repo", register], tools) == 0
    (close,) = [c for c in calls.gh if c[:2] == ["issue", "close"]]
    assert close[close.index("--comment") + 1] == "Fixed by PR #1400."
