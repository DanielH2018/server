"""The waiting gauge `fanout.py land-server` writes: what counts as waiting on a person.

The reason table is driven through the real `autoland.problems`, so a rewording of a reason
there fails here rather than silently dropping that reason to zero.

Run: uv run pytest scripts/dev/tests/fanout_status/test_fanout_operator_waits.py
"""

import json
import re
import subprocess
from _fanout_fakes import fake_tools
from test_fanout_autoland import _pr, _record

from dev.fanout_lib import autoland, operator_waits
from dev.fanout_lib.autoland import Boundaries

# 2026-10-18T01:00:00Z, the stamp `_record` puts in every record's file name.
SAVED = 1792285200.0
NOW = SAVED + 3600
SAMPLE = re.compile(
    r'^homelab_awaiting_operator(_oldest_seconds)?\{reason="[a-z-]+"\} \d+$'
)


def _gauge(tmp_path, server, prs, box=(), ssh=None):
    answer = ssh or subprocess.CompletedProcess([], 0, json.dumps(server), "")
    tools, _ = fake_tools(answers={autoland.SERVER_HOST: answer})
    b = Boundaries(
        tools=tools,
        open_prs=lambda: prs,
        local_records=lambda: list(box),
        clock=lambda: NOW,
        clean=lambda *a: None,
        logins=(autoland.SERVER_HOST,),
    )
    gauge = tmp_path / "textfile" / "fanout_operator_waits.prom"
    gauge.parent.mkdir(exist_ok=True)
    lines = []
    autoland.run(b, tmp_path / "state", out=lines.append, gauge=gauge)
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
    }
    assert set(cases) == {*operator_waits.REASONS, *operator_waits.COORDINATOR_REASONS}
    for reason, (rec, pr) in cases.items():
        assert operator_waits.reason_of(autoland.problems(rec, pr)) == reason, reason


def test_a_reason_the_coordinator_owns_is_left_out_of_the_gauge(tmp_path):
    gauge, _ = _gauge(tmp_path, [_record()], [_pr(headRefOid="b" * 40)])
    assert all(_count(gauge.read_text(), r) == 0 for r in operator_waits.REASONS)


def test_held_server_prs_count_with_the_oldest_ones_age_from_its_record(tmp_path):
    older = _record(5002, outcome="needs-input", file="5002-20261018T000000Z.json")
    gauge, _ = _gauge(
        tmp_path,
        [_record(5001, outcome="needs-input"), older],
        [_pr(5001), _pr(5002)],
    )
    text = gauge.read_text()
    assert gauge.stat().st_mode & 0o777 == 0o644
    assert _count(text, "needs-input") == 2
    assert 'homelab_awaiting_operator_oldest_seconds{reason="needs-input"} 7200' in text
    assert all(
        SAMPLE.match(line) for line in text.splitlines() if not line.startswith("#")
    )
    assert _count(text, "lander-surface") == 0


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
