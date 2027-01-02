"""What the landing that holds the turn does with the members of a green batch.

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_batch_merges.py

`test_land_batch.py` has how a batch forms, and the same fixture and model.
"""

import subprocess
from dataclasses import replace

import pytest

from _land_batch_fakes import (
    GREEN,
    OWN,
    answers,
    head_of,
    land,
)
from deploy_tools.land_lib import batch_members, line
from deploy_tools.land_lib.outcome import Outcome
from deploy_tools.land_lib.tools import CiVerdict
from lib.exit_codes import CI_PENDING


def test_every_member_is_marked_ready_after_the_holders_merge_and_before_theirs(
    batch_of,
):
    ln, _, _ = batch_of(drafts=("7", "9"))
    real = ln.tools.gh
    done = []

    def gh(*args, **kwargs):
        ran = real(*args, **kwargs)
        if args[:2] == ("pr", "ready"):
            done.append(("ready", args[2]))
        elif "PUT" in args and args[3].endswith("/merge"):
            done.append(("merge", args[3].split("/")[-2]))
        return ran

    ln.tools = replace(ln.tools, gh=gh)
    land(ln)
    assert done == [
        ("ready", OWN),
        ("merge", OWN),
        ("ready", "7"),
        ("ready", "9"),
        ("merge", "7"),
        ("merge", "9"),
    ]


def test_a_member_github_will_not_mark_ready_lands_alone_and_the_one_before_merges(
    batch_of, capsys
):
    ln, hub, the_line = batch_of(drafts=("7", "9"))
    real = ln.tools.gh

    def refuses_nine(*args, **kwargs):
        if args == ("pr", "ready", "9"):
            raise subprocess.CalledProcessError(1, "gh", stderr="HTTP 403")
        return real(*args, **kwargs)

    ln.tools = replace(ln.tools, gh=refuses_nine)
    land(ln)
    assert hub.merged == [OWN, "7"]
    # Its label comes off again, so its own landing's run is a full one.
    assert hub.labels["9"] == set() and hub.prs["9"]["isDraft"] is True
    assert answers(the_line, "7", "9") == [line.MERGED, ""]
    assert "PR #9 is not merged" in capsys.readouterr().out


@pytest.mark.parametrize("drafts", [(), ("7",)], ids=["alone", "after-a-green-batch"])
def test_a_landing_whose_own_run_is_red_turns_its_pr_back_to_draft(batch_of, drafts):
    ln, hub, _ = batch_of(drafts=drafts, own_red=[OWN])
    with pytest.raises(Outcome) as ended:
        land(ln)
    assert ended.value.verdict == "pr-ci-red"
    assert hub.prs[OWN]["isDraft"] is True
    assert hub.labels[OWN] == set()


def test_a_member_whose_landing_left_the_line_ends_the_batch_there(
    batch_of, tmp_path, capsys
):
    ln, hub, the_line = batch_of(drafts=("5", "7", "9"))

    class SevenLeavesDuringTheRun(line.Line):
        """PR 7's landing gives up while the holder merges the PRs before it."""

        def answer(self, pr, head, what):
            if pr == "5":
                self.leave("7")
            super().answer(pr, head, what)

    ln.tools = replace(ln.tools, line=SevenLeavesDuringTheRun(tmp_path / "line"))
    land(ln)
    assert hub.merged == [OWN, "5"]
    # Neither it nor the PR stacked on it merged, so each gets a full run.
    assert hub.full_runs == ["7", "9"]
    assert hub.labels["7"] == set() and hub.labels["9"] == set()
    assert answers(the_line, "9") == [""]
    out = capsys.readouterr().out
    assert "PR #7 is not merged (its own landing left the line)" in out


def test_master_moving_under_the_batch_ends_it_before_the_next_member(batch_of, capsys):
    ln, hub, the_line = batch_of(drafts=("7", "9"))
    real = ln.tools.gh

    def another_landing_merges_first(*args, **kwargs):
        done = real(*args, **kwargs)
        if hub.merged == [OWN, "7"]:
            hub.master = "e" * 40
        return done

    ln.tools = replace(ln.tools, gh=another_landing_merges_first)
    land(ln)
    assert hub.merged == [OWN, "7"]
    assert hub.full_runs == ["9"] and hub.labels["9"] == set()
    assert answers(the_line, "7", "9") == [line.MERGED, ""]
    out = capsys.readouterr().out
    assert "the batch's run no longer stands for PR #9: master is eeeeeeee" in out
    assert "PR #9 is not merged" in out


def test_master_moving_during_the_batchs_run_leaves_the_holder_to_the_stale_rules(
    batch_of, capsys
):
    ln, hub, the_line = batch_of(drafts=("7",))
    real = ln.tools.await_ci

    def master_moves_during_the_run(sha, timeout, on_checks):
        if sha == hub.branches.get(f"queue/{OWN}"):
            hub.master = "e" * 40
        return real(sha, timeout, on_checks)

    ln.tools = replace(ln.tools, await_ci=master_moves_during_the_run)
    land(ln)
    # The holder merges as any green head does, and the member is not merged behind it.
    assert hub.merged == [OWN]
    assert "7" not in hub.ever_labelled
    assert answers(the_line, "7") == [""]
    out = capsys.readouterr().out
    assert "the stale-base rules judge it" in out
    assert "the batch's run no longer stands, so its other PRs land alone" in out


def _during_the_run(ln, hub, change) -> None:
    """Run `change` when the landing first reads the batch's run."""
    real = ln.tools.await_ci
    done = []

    def await_ci(sha, timeout, on_checks):
        if sha == hub.branches.get(f"queue/{OWN}") and not done:
            done.append(change())
        return real(sha, timeout, on_checks)

    ln.tools = replace(ln.tools, await_ci=await_ci)


def test_a_member_pushed_during_the_batchs_run_is_not_merged(batch_of, capsys):
    ln, hub, the_line = batch_of(drafts=("7", "9"))
    _during_the_run(ln, hub, lambda: hub.prs["7"].update(headRefOid="f" * 40))
    land(ln)
    # The batch tested its old head, so neither it nor the PR stacked on it is labelled.
    assert hub.merged == [OWN]
    assert hub.ever_labelled == {OWN}
    assert answers(the_line, "7", "9") == ["", ""]
    assert "its head is ffffffff, not the 00000000 the batch stacked" in (
        capsys.readouterr().out
    )


def test_a_member_that_was_marked_ready_and_did_not_merge_gets_a_full_run(
    batch_of, capsys
):
    ln, hub, the_line = batch_of(drafts=("7", "9"), unmergeable=["7"])
    land(ln)
    assert hub.merged == [OWN]
    # Its labelled run skipped every job, so it is converted to draft and back unlabelled, and
    # so is the one stacked on it.
    assert hub.full_runs == ["7", "9"]
    assert hub.labels["7"] == set() and hub.prs["7"]["isDraft"] is False
    assert answers(the_line, "7", "9") == ["", ""]
    assert "PR #7 gets a full run" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("pending", "merged"),
    [
        pytest.param(3, [OWN, "7"], id="room-left"),
        # Twelve polls of 10 s leave 1180 s of the two 650 s budgets, less than the 1200 s a
        # member needs.
        pytest.param(12, [OWN], id="budgets-spent"),
    ],
)
def test_the_members_merge_inside_the_landings_two_merge_budgets(
    batch_of, pending, merged
):
    ln, hub, _ = batch_of(
        drafts=("7",),
        run=[(CI_PENDING, "pending")] * pending + [GREEN],
        opts={"merge_timeout": 650},
    )
    land(ln)
    assert hub.merged == merged
    assert ("7" in hub.ever_labelled) == ("7" in merged)


def test_a_slow_member_leaves_no_budget_for_the_one_behind_it(batch_of):
    ln, hub, the_line = batch_of(drafts=("7", "9"), opts={"merge_timeout": 610})
    # PR 7's short run takes three polls of 10 s, which leaves 1190 s of the 1220 s the two
    # budgets hold, less than the 1200 s PR 9 needs.
    pending = [CiVerdict(CI_PENDING, "pending")] * 3
    its_ci = ln.tools.await_ci

    def await_ci(sha, timeout, on_checks):
        if sha == head_of("7") and not hub.prs["7"]["isDraft"] and pending:
            return pending.pop()
        return its_ci(sha, timeout, on_checks)

    ln.tools = replace(ln.tools, await_ci=await_ci)
    land(ln)
    assert hub.merged == [OWN, "7"]
    # PR 9 gets a full run and no answer, so its own landing lands it.
    assert hub.full_runs == ["9"]
    assert answers(the_line, "9") == [""]


def test_a_holder_that_does_not_merge_after_its_batch_gets_a_full_run(batch_of):
    ln, hub, the_line = batch_of(
        drafts=("7",),
        unmergeable=[OWN],
        opts={"merge_timeout": batch_members.MEMBER_TIMEOUT_S},
    )
    with pytest.raises(Outcome) as ended:
        land(ln)
    assert ended.value.verdict == "merge-timeout"
    assert hub.full_runs == [OWN]
    assert hub.labels[OWN] == set()
    assert hub.merged == [] and "7" not in hub.ever_labelled
    assert answers(the_line, "7") == [""]


def test_a_member_merges_after_a_batch_merge_that_changed_landing_code(batch_of):
    ln, hub, _ = batch_of(drafts=("7", "9"))
    # The holder's own PR changes a module the landing runs.
    ln.tools = replace(
        ln.tools,
        behind=lambda commit: bool(hub.merged),
    )
    land(ln)
    assert hub.merged == [OWN, "7", "9"]


def test_a_hold_set_after_the_holders_merge_keeps_a_k8s_member_unmerged(batch_of):
    k8s = {"files": [{"path": "k8s/roles/sonarr/defaults/main.yml"}]}
    ln, hub, _ = batch_of(drafts=("7",), over={"7": k8s})
    pins = ln.tools.flux.pins
    held = replace(pins, hold=lambda: "abc123" if hub.merged else "none")
    ln.tools = replace(ln.tools, flux=replace(ln.tools.flux, pins=held))
    land(ln)
    assert hub.merged == [OWN]
    assert hub.full_runs == ["7"]
