"""`land.sh --status` ending a remote landing whose record stopped short of its verdict.

Each test hands the read a verdict reader in place of the ssh read of the other host's log.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_status_endings.py
"""

from deploy_tools.land_lib import line
from deploy_tools.land_lib.core.landing_state import State
from deploy_tools.land_lib.outcome import Cause
from diagnostics.probe_lib import core

from _land_status_fakes import NOW, landing, printed


def test_a_remote_landing_whose_verdict_is_logged_after_its_record_reads_ended_is_flagged(
    tmp_path,
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    records = tmp_path / line.DIR.name
    landing(records, "60", "daniel-server", [(State.PROMOTING, NOW - 900)])
    landing(records, "61", "daniel-server", [(State.QUEUED, NOW - 800)])
    entry = {
        "pr": "60",
        "at": int(NOW - 100),
        "rc": 1,
        "line": "VERDICT: deploy-failed (PR #60, abc)",
        "cause": Cause.SOAK_FAILED,
    }
    asked = []

    def verdicts(host: str) -> list[dict]:
        asked.append(host)
        return [entry]

    found = printed(tmp_path, verdicts=verdicts)
    assert [r["pr"] for r in found["landings"]] == ["61"]
    (row,) = found["ended"]
    assert (row["pr"], row["state"], row["since"], row["verdict"]) == (
        "60",
        "verdict",
        NOW - 100,
        "deploy-failed",
    )
    assert (row["cause"], row["next"], row["history"][-1][0]) == (
        "soak-failed",
        "operator",
        "promoting",
    )
    assert asked == ["daniel-server"]


def test_a_verdict_log_that_cannot_be_read_leaves_the_landing_unknown_is_flagged(
    tmp_path,
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    landing(
        tmp_path / line.DIR.name,
        "63",
        "daniel-server",
        [(State.PROMOTING, NOW - 100)],
    )

    def unreadable(host: str) -> list[dict]:
        raise core.Unreadable(f"could not read {host}")

    found = printed(tmp_path, verdicts=unreadable)
    assert [(r["pr"], r["alive"]) for r in found["landings"]] == [("63", None)]
    assert found["ended"] == []
