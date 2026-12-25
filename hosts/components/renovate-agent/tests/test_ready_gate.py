"""The hourly timer starts a run only for a PR the lander would take without a person.

Run: uv run pytest hosts/components/renovate-agent/tests/test_ready_gate.py
"""

import json
import re
from datetime import UTC, datetime

import pytest
import ready_gate
from agent_toolbox import AgentTools
from test_land_renovate_pr import EVENTS, GOOD, HEAD, REST_FILES, SOAKED

NOW = 1_800_000_000.0
MIN, HOUR = 60.0, 3600.0
FLOOR = "hosts/\n"
ON_FLOOR = [{"status": "modified", "filename": "hosts/vars.txt"}]


def iso(moment: float) -> str:
    return datetime.fromtimestamp(moment, UTC).isoformat()


def review(state="APPROVED", login="DanielH2018", oid=HEAD, at=NOW - 2 * HOUR):
    return {
        "author": {"login": login},
        "state": state,
        "commit": {"oid": oid},
        "submittedAt": iso(at),
    }


class Github:
    """One open Renovate PR whose CI finished at `ci_at`; `rc` is every `gh` call's exit code."""

    def __init__(self, ci_at=NOW - 2 * HOUR, ci="success", soak=SOAKED, rc=0, **pr):
        self.pr = {**GOOD, "title": "Update sonarr", "body": "", "reviews": [], **pr}
        self.files = pr.get("rest", REST_FILES)
        self.ci_at, self.ci, self.soak, self.rc = ci_at, ci, soak, rc
        self.calls = 0

    def run(self, argv, **_):
        self.calls += 1
        path = argv[-1]
        if argv[1:3] == ["pr", "list"]:
            answer: object = [self.pr]
        elif argv[1:3] == ["pr", "view"]:
            answer = self.pr
        elif "/check-runs" in path:
            run = {"status": "completed", "conclusion": self.ci}
            run |= {"name": ready_gate.CI_GATE_NAME, "completed_at": iso(self.ci_at)}
            answer = {"check_runs": [run]}
        elif "/statuses" in path:
            answer = [self.soak]
        elif "/files" in path:
            answer = [self.files]
        elif "/activity" in path:
            answer = [EVENTS]
        else:
            raise AssertionError(argv)
        return self.rc, json.dumps(answer)


def prometheus(hold: str | None = "0", window: str | None = "0"):
    gauges = dict(zip(ready_gate.BLOCKERS, (hold, window), strict=True))
    return {
        "status": "success",
        "data": {
            "result": [
                {"metric": {"__name__": name}, "value": [NOW, value]}
                for name, value in gauges.items()
                if value is not None
            ]
        },
    }


@pytest.fixture
def gate(tmp_path):
    """Runs the check once against a fake GitHub and Prometheus, on state that persists."""
    config, floor = tmp_path / "config.env", tmp_path / "floor"
    floor.write_text(FLOOR)

    def check(github, prom=None, now=NOW, cap=2, last_start=None):
        config.write_text(
            f"REPO=o/r\nSTATE_DIR={tmp_path}\nREADY_DAILY_CAP={cap}\nREADY_QUIET_MIN=60\n"
            "REBOOT_WEEKDAY=0\nREBOOT_HOUR=7\nREBOOT_MINUTE=30\n"
        )
        if last_start is not None:
            (tmp_path / ready_gate.LAST_START_FILE).write_text(str(int(last_start)))
        return ready_gate.main(
            AgentTools(run=github.run),
            str(config),
            lambda _url: prometheus() if prom is None else prom,
            str(floor),
            now,
        )

    return check


@pytest.mark.parametrize(
    "github",
    [
        Github(),
        Github(soak=[]),
        Github(rest=ON_FLOOR, reviews=[review()]),
    ],
    ids=["soaked", "no-soak-status", "approved-on-the-floor"],
)
def test_a_landable_pr_starts_a_run(gate, github):
    assert gate(github) == ready_gate.RUN


@pytest.mark.parametrize(
    "github",
    [
        Github(ci="failure"),
        Github(ci_at=NOW - 59 * MIN),
        Github(soak=[{**SOAKED[0], "state": "pending"}]),
        Github(body="🚦 **Automerge**: Enabled."),
        Github(title="Update pip deps (manual — track the app)"),
        Github(headRefName="renovate/x-(manual-k8s_autodeploy-false)"),
        Github(author={"login": "DanielH2018"}),
        Github(rest=ON_FLOOR),
        Github(rest=ON_FLOOR, reviews=[review(oid="d" * 40)]),
        Github(rest=ON_FLOOR, reviews=[review(login="someone")]),
        Github(
            rest=ON_FLOOR,
            reviews=[review(), review(state="CHANGES_REQUESTED", at=NOW - HOUR)],
        ),
        Github(rc=1),
    ],
    ids=[
        "red-ci",
        "inside-the-quiet-period",
        "soaking",
        "renovate-merges-it",
        "manual",
        "denied-role",
        "another-author",
        "floor-unapproved",
        "older-head-approved",
        "another-approver",
        "approval-withdrawn",
        "github-unreadable",
    ],
)
def test_a_pr_nobody_can_land_yet_starts_nothing(gate, github):
    assert gate(github) == ready_gate.SKIP


def test_a_fresh_approval_makes_an_old_pr_landable_again(gate):
    github = Github(
        ci_at=NOW - 48 * HOUR, rest=ON_FLOOR, reviews=[review(at=NOW - 2 * HOUR)]
    )
    assert gate(github, last_start=NOW - 5 * HOUR) == ready_gate.RUN


@pytest.mark.parametrize(
    "prom",
    [
        prometheus(hold="1"),
        prometheus(window="1"),
        prometheus(hold=None),
        {"status": "error"},
    ],
    ids=["held", "reboot-window", "no-hold-series", "query-failed"],
)
def test_nothing_starts_unless_promotion_is_known_to_be_open(gate, prom):
    assert gate(Github(), prom) == ready_gate.SKIP


@pytest.mark.parametrize(
    ("at", "code"),
    [
        ("2026-12-26T22:40+00:00", ready_gate.RUN),
        ("2026-12-27T01:40+00:00", ready_gate.SKIP),
        ("2026-12-27T08:40+00:00", ready_gate.RUN),
    ],
)
def test_no_run_starts_that_the_weekly_reboot_could_kill(gate, at, code):
    """Prometheus reads the no-promotion window as closed at 01:40, and it opens at 02:05."""
    now = datetime.fromisoformat(at).timestamp()
    assert gate(Github(ci_at=now - 2 * HOUR), now=now) == code


def test_a_pr_starts_one_run_and_the_daily_run_counts(gate):
    assert gate(Github()) == ready_gate.RUN
    assert gate(Github(), now=NOW + HOUR) == ready_gate.SKIP
    newer = Github(ci_at=NOW + 2 * HOUR)
    later = NOW + 4 * HOUR
    assert gate(newer, now=later, last_start=NOW + 3 * HOUR) == ready_gate.SKIP
    assert gate(newer, now=later, last_start=NOW + HOUR) == ready_gate.RUN


def test_the_cap_holds_for_a_day_and_reads_nothing_from_github(gate):
    for start in (NOW, NOW + 3 * HOUR):
        assert gate(Github(ci_at=start - 2 * HOUR), now=start) == ready_gate.RUN
    third = Github(ci_at=NOW + 4 * HOUR)
    assert gate(third, now=NOW + 6 * HOUR) == ready_gate.SKIP
    assert third.calls == 0
    assert gate(third, now=NOW + 25 * HOUR) == ready_gate.RUN


def test_a_cap_of_zero_turns_triggered_runs_off(gate):
    assert gate(Github(), cap=0) == ready_gate.SKIP


def test_the_query_asks_for_every_blocker():
    asked = []
    ready_gate.blocker(lambda url: asked.append(url) or prometheus())
    assert all(re.search(name, asked[0]) for name in ready_gate.BLOCKERS)
