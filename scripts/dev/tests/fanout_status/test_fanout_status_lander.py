"""`status` reads a daniel-server batch that stopped at its PR as its coordinator's to land.

The rulings come from the lines a real `autoland` pass prints.

Run: uv run pytest scripts/dev/tests/fanout_status/test_fanout_status_lander.py
"""

import json
from dataclasses import replace

import pytest

from dev.fanout_lib import operator_waits, own_surface, wait_probe
from dev.fanout_lib.account import OWN
from dev.fanout_lib.branch_pr import BranchPrs
from dev.fanout_lib.brief import LANDS
from dev.fanout_lib.manifest import Batch, Manifest, save
from dev.fanout_lib.place import main
from dev.fanout_lib.batch_state import BatchState
from dev.fanout_lib.status import (
    ELIGIBLE_STEP,
    NEXT_STEP,
    UNRULED_STEP,
    collect,
    held_batches,
    landing_step,
)
from dev.fanout_lib.status_view import one_line
from lib.exit_codes import FANOUT_PLACE_FAILED, FANOUT_PLACE_OK
from _fanout_fakes import fake_tools, ok
from test_fanout_autoland import _Pass, _pr, _record

PR = "https://github.com/DanielH2018/server/pull/1500"
B = Batch("b", "daniel-server", "/w/b", "worktree-fanout-b", "fanout-b", [1], "t")
STOPPED_AT_ITS_PR = (
    "=== b\nActiveState=inactive\nResult=success\nExecMainStatus=0\n--- stderr\n--- report\n"
    f'{{"type":"result","result":"Opened {PR} for #1."}}\n'
)


def _pass(tmp_path, ran_as="newest", unit="inactive", record=None, pr=None) -> str:
    """The landing host's reply about PR 1500: what a real pass printed about it.

    Args:
        tmp_path: the pass's scratch state.
        ran_as: the invocation id the pass's lines carry; the unit's own is `newest`.
        unit: the lander unit's ActiveState.
        record: what the batch's review record differs in from a clean one.
        pr: what the PR differs in from an eligible one.
    """
    one = _Pass(
        [_record(1500, batch="b", **(record or {}))],
        [_pr(1500, headRefName=B.branch, **(pr or {}))],
    )
    one.run(tmp_path, dry_run=True)
    entries = "\n".join(
        json.dumps({"MESSAGE": line, "_SYSTEMD_INVOCATION_ID": ran_as})
        for line in one.lines
    )
    return f"ActiveState={unit}\nInvocationID=newest\n{entries}\n"


SURFACE = {"files": [{"path": ".claude/rules/python-layout.md"}]}
HELD = "#1500 is not landed; land it with land.sh"


def _step(step: str, account=OWN) -> str:
    return landing_step(step, "1500", account)


def _collect(lander: str, held=None, answered: bool = True) -> tuple[dict, int]:
    """The batch's row and tier.

    Args:
        lander: the landing host's reply.
        held: the PRs GitHub holds for the branch; the open PR by default.
        answered: False for a read of the branch's PRs that failed.
    """
    tools, run = fake_tools(branch_prs={B.branch: (held or [PR]) if answered else None})
    run.answers_by_call = [ok(STOPPED_AT_ITS_PR), ok(lander)]
    (row,), tier = collect(Manifest("r", "o", [B]), tools, one_line)
    assert run.host_calls[1][0] == LANDS
    return row, tier


def test_a_pr_on_the_landing_paths_surface_reads_as_the_coordinators(tmp_path):
    row, tier = _collect(_pass(tmp_path, pr=SURFACE))
    assert (row["state"], tier) == (BatchState.NEEDS_INPUT, FANOUT_PLACE_FAILED)
    assert (
        f"needs input: {HELD}. Its ruling: it changes the lander's own" in row["line"]
    )


@pytest.mark.parametrize(
    ("pr", "other"),
    [
        (SURFACE, "it changes the lander's own surface"),
        (
            {"files": [{"path": f"docs/{n}.md"} for n in range(own_surface.FILE_CAP)]},
            "it changes 100 files, at the listing cap",
        ),
    ],
    ids=["the-landers-own-surface", "the-listing-cap"],
)
def test_a_question_for_the_operator_is_shown_before_any_other_hold(
    tmp_path, pr, other
):
    ask = "Should the read-only root go to qbittorrent first?"
    row, tier = _collect(_pass(tmp_path, record={"operator_ask": ask}, pr=pr))
    line = row["line"]
    assert (row["state"], tier) == (BatchState.NEEDS_INPUT, FANOUT_PLACE_FAILED)
    assert f"#1500 is not landed; {NEXT_STEP['operator-step']}" in line
    assert -1 < line.find(ask) < line.find(other)
    assert "land it with" not in line


# A real review's question, longer than a status line keeps.
LONG_ASK = (
    "k8s/roles/qbittorrent/builder.py: the issue said to try the read-only root on a role without "
    "the stateful hold first, so should this untried read-only root go to qbittorrent first, where "
    "a failed start writes a hold that only the operator can clear?"
)


def test_a_long_question_is_shortened_so_the_other_hold_and_the_link_still_show(
    tmp_path,
):
    row, _tier = _collect(
        _pass(tmp_path, record={"operator_ask": LONG_ASK}, pr=SURFACE)
    )
    text = row["line"].partition("needs input: ")[2]
    assert LONG_ASK[:120] in text and LONG_ASK not in text
    assert text.index(LONG_ASK[:120]) < text.index("also held: it changes the lander's")
    assert text.endswith(PR)
    assert len(text) < 450


@pytest.mark.parametrize(
    ("record", "pr", "other"),
    [
        ({"remaining": 1}, None, "1 findings remain"),
        (None, {"headRefOid": "b" * 40}, "the head moved"),
        ({"review_error": "timed out"}, None, "the review did not complete"),
    ],
    ids=["findings-remain", "the-head-moved", "the-review-did-not-complete"],
)
def test_a_question_is_shown_before_what_the_review_record_says(
    tmp_path, record, pr, other
):
    record = {**(record or {}), "operator_ask": "Rule on the grant?"}
    line = _collect(_pass(tmp_path, record=record, pr=pr))[0]["line"]
    assert NEXT_STEP["operator-step"] in line
    assert -1 < line.find("Rule on the grant?") < line.find(other)


def test_an_eligible_pr_reads_as_the_coordinators_to_land(tmp_path):
    row, tier = _collect(_pass(tmp_path))
    assert (row["state"], tier) == (BatchState.NEEDS_INPUT, FANOUT_PLACE_FAILED)
    assert (
        f"needs input: #1500 is not landed; {_step(ELIGIBLE_STEP)}. {PR}" in row["line"]
    )


@pytest.mark.parametrize(
    ("answered", "state"),
    [
        (True, "is not landed"),
        (False, "may be merged, GitHub did not answer"),
    ],
    ids=["open", "github-unread"],
)
def test_a_pr_no_pass_ruled_on_is_checked_for_an_operator_step_first(answered, state):
    row, tier = _collect("", answered=answered)
    assert (row["state"], tier) == (BatchState.NEEDS_INPUT, FANOUT_PLACE_FAILED)
    assert f"needs input: #1500 {state}; {_step(UNRULED_STEP)}." in row["line"]


@pytest.mark.parametrize(
    ("pr", "record", "step"),
    [
        ({"headRefOid": "b" * 40}, None, "read the commits pushed since the review"),
        (None, {"ci_gate": "failed: pytest"}, "read its PR's checks"),
        (None, {"review_error": "timed out"}, "review its diff"),
    ],
    ids=["the-head-moved", "the-ci-gate-did-not-pass", "the-review-did-not-complete"],
)
def test_a_ruling_the_coordinator_clears_names_its_step(tmp_path, pr, record, step):
    row, tier = _collect(_pass(tmp_path, record=record, pr=pr))
    assert (row["state"], tier) == (BatchState.NEEDS_INPUT, FANOUT_PLACE_FAILED)
    assert f"#1500 is not landed; {step}" in row["line"]


def test_a_pr_merged_by_its_coordinator_reads_landed():
    row, tier = _collect("", held=BranchPrs(merged=(PR,)))
    assert (row["state"], tier) == ("landed", FANOUT_PLACE_OK)
    assert row["line"] == f"b on daniel-server: landed {PR}"


@pytest.mark.parametrize(
    ("unit", "step"),
    [("inactive", UNRULED_STEP), ("activating", NEXT_STEP["lander-surface"])],
    ids=["the-newest-pass-ended-without-it", "the-newest-pass-still-runs"],
)
def test_a_ruling_from_an_earlier_pass_holds_only_while_the_newest_runs(
    tmp_path, unit, step
):
    row, _tier = _collect(_pass(tmp_path, ran_as="earlier", unit=unit, pr=SURFACE))
    assert f"#1500 is not landed; {_step(step)}" in row["line"]


@pytest.mark.parametrize("ran_as", ["newest", "earlier"])
def test_a_batch_is_held_only_while_a_pass_rules_on_its_pr(tmp_path, ran_as):
    """`held_batches` never asks GitHub, and a PR no pass names may have been landed."""
    tools, run = fake_tools()
    run.answers_by_call = [ok(STOPPED_AT_ITS_PR), ok(_pass(tmp_path, ran_as=ran_as))]
    held = held_batches([B], tools)
    assert [state for state, _ in held.values()] == (
        [BatchState.NEEDS_INPUT] if ran_as == "newest" else []
    )


def test_a_pass_holds_by_its_own_rulings_not_by_an_earlier_passs_line(tmp_path):
    """Its unit reads `activating`, so the journal still offers the line of a PR landed since."""
    tools, run = fake_tools()
    earlier = _pass(tmp_path, ran_as="earlier", unit="activating")
    run.answers_by_call = [ok(STOPPED_AT_ITS_PR), ok(earlier)]
    assert held_batches([B], tools, ruled={}) == {}


def test_the_wait_probe_wakes_on_a_pr_its_coordinator_lands(tmp_path):
    save(Manifest("20260101T000010Z", "o", [B]), root=tmp_path / "runs")
    tools, run = fake_tools(branch_prs={B.branch: [PR]})
    run.answers_by_call = [ok(STOPPED_AT_ITS_PR), ok(_pass(tmp_path, pr=SURFACE))]

    def status(run_id):
        root = ["--manifest-root", str(tmp_path / "runs")]
        return wait_probe.read_status(run_id, lambda argv: main([*argv, *root], tools))

    reading = wait_probe.read(["20260101T000010Z"], status)
    assert reading.state == "needs-attention"
    assert HELD in reading.detail


def test_runs_shows_a_pr_its_coordinator_lands_in_place_of_standing(tmp_path, capsys):
    save(Manifest("20260101T000010Z", "o", [B]), root=tmp_path / "runs")
    tools, run = fake_tools()
    run.answers_by_call = [ok(STOPPED_AT_ITS_PR), ok(_pass(tmp_path, pr=SURFACE))]
    assert main(["runs", "--manifest-root", str(tmp_path / "runs")], tools) == 0
    count, _run, batch = capsys.readouterr().out.splitlines()
    assert count == "1 needs-input"
    assert f"b on daniel-server: {B.branch} #1 needs input: {HELD}" in batch


def test_an_agent_users_pr_is_landed_as_that_user(tmp_path):
    """Its `land.sh` hands the PR to the lander that holds the approval list."""
    b = replace(B, user="claude", branch="worktree-claude+fanout-b")
    tools, run = fake_tools(branch_prs={b.branch: [PR]})
    run.answers_by_call = [ok(STOPPED_AT_ITS_PR), ok(_pass(tmp_path))]
    (row,), _ = collect(Manifest("r", "o", [b]), tools, one_line)
    assert (
        'land it as claude: `ssh claude@daniel-box "bash -lc '
        "'cd /var/lib/claude/server && ./scripts/deploy_tools/land.sh --pr 1500 "
    ) in row["line"]


def test_every_reason_a_ruling_names_has_a_next_step():
    assert set(NEXT_STEP) == {
        *operator_waits.REASONS,
        *operator_waits.COORDINATOR_REASONS,
    }
