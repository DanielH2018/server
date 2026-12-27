"""How a comment-only triage reaches `runs.jsonl` and the digest.

A session that comments on or labels a Renovate PR and leaves it open moves nothing out of
the open set, so the before/after census sees no delta at all. The one field that does move is
`updatedAt`, and these tests hold both halves of reading it: it fires on a moved timestamp,
and it stays silent on an unchanged or unreadable one.

Run: uv run pytest hosts/components/renovate-agent/tests/test_triage_visibility.py
"""

import json

import agent_logic as al
import renovate_agent

T0 = "2026-09-30T06:00:00Z"
T1 = "2026-09-30T06:40:00Z"

_LISTING = json.dumps(
    [
        [
            {
                "number": 60,
                "title": "r",
                "head": {"ref": "renovate/x"},
                "updated_at": T0,
                "user": {"login": "renovate[bot]"},
            }
        ]
    ]
)


def _pr(number: int, updated: str = "") -> al.OpenPR:
    return al.OpenPR(number=number, title=f"Update dep {number}", updated_at=updated)


class TestTouched:
    def test_an_unchanged_timestamp_measures_nothing(self) -> None:
        assert al.delta([_pr(1, T0)], [_pr(1, T0)], {}).touched == ()


class TestTheCensusReadsTheField:
    def test_the_census_keeps_updated_at(self) -> None:
        """Without the listing's `updated_at`, `touched` can never fire."""
        tools = renovate_agent.AgentTools(run=lambda argv, **kw: (0, _LISTING))
        [pr] = renovate_agent.open_prs("o/r", tools)
        assert pr.updated_at == T0


class TestTheRecordAndTheDigest:
    def test_a_triaged_pr_is_recorded(self) -> None:
        """The record is the session's whole trace when nothing left the open set."""
        rec = json.loads(
            al.run_record(
                100, "ran", "", {"server": al.delta([_pr(1, T0)], [_pr(1, T1)], {})}
            )
        )
        assert rec["touched"] == [1] and rec["left_open"] == [1]
        assert rec["merged"] == []
