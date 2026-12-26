"""The default views of `place status`, `place runs` and `place launch`: a count, then exceptions.

Run: uv run pytest scripts/dev/tests/fanout_status/test_fanout_status_view.py
"""

import json

from dev.fanout_lib.manifest import SWEEP_KEPT_LIMIT, Batch, Manifest, save
from dev.fanout_lib.place import main
from dev.fanout_lib.status_view import runs_lines, status_lines
from _fanout_fakes import fake_tools, ok

PR = "https://github.com/o/r/pull/9"


def _row(batch, state, pr_url="", text="", unconfirmed=False):
    line = f"{batch} on daniel-box: {state}"
    if pr_url:
        line += f" {pr_url}"
    if text:
        line += f" {text}"
    return {
        "batch": batch,
        "state": state,
        "pr_url": pr_url,
        "line": line,
        "pr_unconfirmed": unconfirmed,
    }


ROWS = [
    _row("1", "landed", PR),
    _row("2", "cleaned"),
    _row("3", "running"),
    _row("4", "done", PR, "Opened it. Then filed #2."),
    _row("5", "needs-input", "", "which host?"),
]


def test_status_counts_a_settled_batch_and_lists_the_rest():
    assert status_lines(ROWS, show_all=False) == [
        "1 landed, 1 cleaned, 1 running, 1 done, 1 needs-input",
        "3 on daniel-box: running",
        f"4 on daniel-box: done {PR}",
        "5 on daniel-box: needs-input which host?",
    ]


# A batch on the landing host that opened its PR and whose land log holds a verdict.
DONE = (
    "=== 1\nActiveState=inactive\nResult=success\nExecMainStatus=0\n--- stderr\n--- report\n"
    + json.dumps({"type": "result", "result": f"Opened {PR}."})
    + "\n--- verdict\nVERDICT: settled\n"
)


def test_status_keeps_a_done_batch_and_its_url_when_github_cannot_be_asked(
    tmp_path, capsys
):
    done = Batch("1", "daniel-box", "/w1", "b1", "u1", [1], "t")
    save(Manifest("20260101T000011Z", "o", [done]), root=tmp_path)
    tools, _ = fake_tools(answers={"daniel-box": ok(DONE)}, branch_prs={"b1": None})
    argv = ["status", "20260101T000011Z", "--json", "--manifest-root", str(tmp_path)]
    assert main(argv, tools) == 0
    [row] = json.loads(capsys.readouterr().out)
    assert (row["state"], row["pr_url"], row["pr_unconfirmed"]) == ("done", PR, True)


def test_status_names_the_batches_github_could_not_be_asked_about_once():
    rows = [
        _row("3", "running"),
        _row("4", "done", PR, unconfirmed=True),
        _row("6", "done", PR, unconfirmed=True),
    ]
    count, *batches = status_lines(rows, show_all=False)
    counts, _, note = count.partition("; ")
    assert counts == "1 running, 2 done"
    assert "4, 6" in note
    assert batches == [
        "3 on daniel-box: running",
        f"4 on daniel-box: done {PR}",
        f"6 on daniel-box: done {PR}",
    ]


def test_runs_names_a_batch_the_sweep_stopped_on_with_its_kept_line():
    stopped = Batch("3", "daniel-server", "/w3", "worktree-fanout-3", "u3", [3], "t")
    for _ in range(SWEEP_KEPT_LIMIT):
        stopped = stopped.kept_by_clean("kept: /w3 not merged")
    lines = runs_lines([Manifest("20260103T000010Z", "c", [stopped])], show_all=False)
    assert lines == [
        "1 sweep-stopped",
        "20260103T000010Z  orchestrator c",
        "  3 on daniel-server: worktree-fanout-3 #3 sweep-stopped: kept: /w3 not merged",
    ]
