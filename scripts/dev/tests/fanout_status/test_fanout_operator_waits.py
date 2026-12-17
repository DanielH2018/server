"""The waiting gauge `fanout.py land-server` writes: what counts as waiting on a person.

The reason table is driven through the real `autoland.problems`, so a rewording of a reason
there fails here rather than silently dropping that reason to zero.

Run: uv run pytest scripts/dev/tests/fanout_status/test_fanout_operator_waits.py
"""

import json
import re
import subprocess
from dataclasses import replace

from _fanout_fakes import fake_tools
from _findings_fakes import operator_comment
from test_fanout_autoland import _pr, _record

from dev.fanout_lib import autoland, operator_waits
from dev.fanout_lib.autoland import Boundaries
from dev.findings_lib.issue_model import claim_comment, parse_issue

# 2026-10-18T01:00:00Z, the stamp `_record` puts in every record's file name.
SAVED = 1792285200.0
NOW = SAVED + 3600
SAMPLE = re.compile(
    r"^(homelab_awaiting_operator(_oldest_seconds)?\{reason|findings_issues\{state"
    r'|fanout_batch_capacity\{host)="[a-z-]+"\} \d+$'
)


def _issue_json(number, *labels, claimed=False):
    comments = (
        [operator_comment(claim_comment("worktree-a", None, "t"))] if claimed else []
    )
    return {
        "number": number,
        "title": f"issue {number}",
        "state": "OPEN",
        "body": "",
        "labels": [{"name": n} for n in ("claude", *labels)],
        "comments": comments,
        "blockedBy": {"nodes": []},
    }


def _issue(number, *labels, claimed=False, not_before=None):
    issue = parse_issue(_issue_json(number, *labels, claimed=claimed))
    return replace(issue, fields={"Not Before": not_before} if not_before else {})


def _no_issues():
    return []


def _gauge(tmp_path, server, prs, box=(), ssh=None, issues=_no_issues):
    answer = ssh or subprocess.CompletedProcess([], 0, json.dumps(server), "")
    tools, _ = fake_tools(answers={autoland.SERVER_HOST: answer})
    b = Boundaries(
        tools=tools,
        open_prs=lambda: prs,
        prepare=lambda *a: tmp_path,
        start=lambda *a: subprocess.CompletedProcess([], 0, "", ""),
        release=lambda *a: None,
        running=lambda n: False,
        local_records=lambda: list(box),
        open_issues=issues,
        clock=lambda: NOW,
        clean=lambda *a: None,
    )
    gauge = tmp_path / "textfile" / "fanout_operator_waits.prom"
    gauge.parent.mkdir(exist_ok=True)
    lines = []
    autoland.run(
        b, tmp_path / "primary", tmp_path / "state", out=lines.append, gauge=gauge
    )
    return gauge, "\n".join(lines)


def _count(text, reason):
    found = re.search(
        rf'^homelab_awaiting_operator\{{reason="{reason}"\}} (\d+)$', text, re.M
    )
    assert found, f"no sample for reason={reason}: {text}"
    return int(found[1])


def test_every_waiting_reason_is_named_by_the_text_problems_returns():
    """The named members: each reason a person must clear, reached through `problems` itself."""
    cases = {
        "lander-surface": (
            _record(),
            _pr(files=[{"path": ".github/workflows/ci.yml"}]),
        ),
        "operator-step": (_record(), _pr(body="## Before merge\n- [ ] run the diff\n")),
        "findings-remain": (_record(remaining=2), _pr()),
        "needs-input": (_record(outcome="needs-input"), _pr()),
        "head-moved": (_record(), _pr(headRefOid="b" * 40)),
        "ci-gate": (_record(ci_gate="failed: pytest"), _pr()),
        "review-incomplete": (_record(review_error="timed out"), _pr()),
        "agent-lands": (_record(), _pr(headRefName="worktree-claude+fanout-5001")),
    }
    assert set(cases) == {*operator_waits.REASONS, *operator_waits.COORDINATOR_REASONS}
    for reason, (rec, pr) in cases.items():
        assert operator_waits.reason_of(autoland.problems(rec, pr)) == reason, reason


def test_a_reason_that_waits_on_the_pipeline_is_not_counted():
    for rec, pr in (
        (_record(), _pr(isDraft=True)),
        (_record(head=""), _pr()),
        (_record(), _pr()),
    ):
        assert operator_waits.reason_of(autoland.problems(rec, pr)) == ""


def test_a_reason_the_coordinator_owns_is_left_out_of_the_gauge(tmp_path):
    gauge, _ = _gauge(tmp_path, [_record()], [_pr(headRefOid="b" * 40)])
    assert all(_count(gauge.read_text(), r) == 0 for r in operator_waits.REASONS)


def test_a_held_server_pr_counts_with_its_age_from_the_record(tmp_path):
    gauge, _ = _gauge(
        tmp_path,
        [_record(5001, outcome="needs-input")],
        [_pr(5001)],
    )
    text = gauge.read_text()
    assert _count(text, "needs-input") == 1
    assert 'homelab_awaiting_operator_oldest_seconds{reason="needs-input"} 3600' in text
    assert all(
        SAMPLE.match(line) for line in text.splitlines() if not line.startswith("#")
    )
    assert _count(text, "lander-surface") == 0


def test_a_wait_ends_when_its_pr_is_no_longer_open(tmp_path):
    gauge, _ = _gauge(tmp_path, [_record(5001, outcome="needs-input")], [])
    assert _count(gauge.read_text(), "needs-input") == 0


def test_a_box_batch_counts_only_what_holds_its_own_landing(tmp_path):
    box = [
        _record(6001, outcome="needs-input"),
        _record(6002),
    ]
    prs = [_pr(6001), _pr(6002, files=[{"path": ".claude/settings.json"}])]
    gauge, _ = _gauge(tmp_path, [], prs, box=box)
    text = gauge.read_text()
    assert _count(text, "needs-input") == 1
    assert _count(text, "lander-surface") == 0


def test_an_unreadable_daniel_server_writes_no_gauge(tmp_path):
    gauge, text = _gauge(
        tmp_path, [], [_pr()], ssh=subprocess.CompletedProcess([], 255, "", "no route")
    )
    assert "records unreadable" in text
    assert not gauge.exists()


def test_a_dry_run_writes_no_gauge(tmp_path):
    tools, _ = fake_tools(
        answers={autoland.SERVER_HOST: subprocess.CompletedProcess([], 0, "[]", "")}
    )
    b = Boundaries(
        tools=tools, open_prs=lambda: [], local_records=list, open_issues=list
    )
    gauge = tmp_path / "fanout_operator_waits.prom"
    autoland.run(b, tmp_path, tmp_path, dry_run=True, out=lambda _: None, gauge=gauge)
    assert not gauge.exists()


def test_the_written_file_is_world_readable(tmp_path):
    gauge, _ = _gauge(tmp_path, [], [])
    assert gauge.stat().st_mode & 0o777 == 0o644


def test_each_issue_lands_in_one_state_and_an_operator_hold_wins():
    issues = [
        _issue(1),
        _issue(2, claimed=True),
        _issue(3, not_before="2026-10-20"),
        _issue(4, not_before="2026-10-17"),
        _issue(5, "operator-assist", claimed=True),
        _issue(6, "operator-only", not_before="2026-10-20"),
        parse_issue(
            {
                **_issue_json(7, claimed=True),
                "blockedBy": {"nodes": [{"number": 9, "state": "OPEN"}]},
            }
        ),
        parse_issue(
            {
                **_issue_json(8),
                "blockedBy": {"nodes": [{"number": 9, "state": "CLOSED"}]},
            }
        ),
    ]
    assert operator_waits.issue_states(issues, "2026-10-18") == {
        "free": 3,
        "claimed": 1,
        "deferred": 1,
        "blocked": 1,
        "operator-assist": 1,
        "operator-only": 1,
    }


def test_the_pass_writes_the_queue_and_each_hosts_capacity(tmp_path):
    gauge, _ = _gauge(
        tmp_path, [], [], issues=lambda: [_issue(1), _issue(2, claimed=True)]
    )
    text = gauge.read_text()
    assert 'findings_issues{state="free"} 1' in text
    assert 'findings_issues{state="claimed"} 1' in text
    assert 'fanout_batch_capacity{host="daniel-box"} 6' in text
    assert 'fanout_batch_capacity{host="daniel-server"} 6' in text


def test_a_failed_issue_read_keeps_the_waits_and_drops_the_queue(tmp_path):
    def broken():
        raise OSError("gh: HTTP 502")

    gauge, text = _gauge(
        tmp_path, [_record(5001, outcome="needs-input")], [_pr(5001)], issues=broken
    )
    body = gauge.read_text()
    assert "issue queue not read: gh: HTTP 502" in text
    assert _count(body, "needs-input") == 1
    assert "findings_issues" not in body


def _stamps(tmp_path):
    return json.loads((tmp_path / "state" / operator_waits.STAMPS_FILE).read_text())


def test_a_pr_first_seen_held_is_stamped_with_the_pass_time(tmp_path):
    _gauge(tmp_path, [_record(5001, outcome="needs-input")], [_pr(5001)])
    assert _stamps(tmp_path) == [{"pr": 5001, "reason": "needs-input", "since": NOW}]


def test_a_wait_closes_when_the_pr_is_released_or_changes_reason():
    open_ = [{"pr": 7, "reason": "operator-step", "since": 100}]
    assert operator_waits.restamp(open_, {7: "operator-step"}, 900) == open_
    assert operator_waits.restamp(open_, {}, 900) == [{**open_[0], "until": 900}]
    assert operator_waits.restamp(open_, {7: "needs-input"}, 900) == [
        {**open_[0], "until": 900},
        {"pr": 7, "reason": "needs-input", "since": 900},
    ]


def test_a_closed_wait_is_kept_for_sixty_days_and_a_torn_stamp_is_dropped():
    old = {"pr": 1, "reason": "x", "since": 0, "until": 10}
    fresh = {"pr": 2, "reason": "x", "since": 0, "until": 10 + 86400}
    now = 10 + operator_waits.STAMP_KEEP_S + 1
    assert operator_waits.restamp([old, fresh, {"pr": "x"}, {}], {}, now) == [fresh]


def test_an_unreadable_daniel_server_leaves_the_stamps_as_they_were(tmp_path):
    stamps = tmp_path / "state" / operator_waits.STAMPS_FILE
    stamps.parent.mkdir()
    stamps.write_text('[{"pr": 5001, "reason": "needs-input", "since": 1}]')
    _gauge(
        tmp_path,
        [],
        [],
        ssh=subprocess.CompletedProcess([], 255, "", "ssh: connect refused"),
    )
    assert operator_waits.read_stamps(stamps) == [
        {"pr": 5001, "reason": "needs-input", "since": 1}
    ]
