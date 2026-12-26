"""Which account a launched batch runs as, and that its commands and its record follow that account.

Run: uv run pytest scripts/dev/tests/fanout/test_fanout_routing.py
"""

import subprocess

import pytest

from dev.fanout_lib.account import AGENT, OWN
from dev.fanout_lib.manifest import Batch, Manifest, all_runs, save
from dev.fanout_lib.place import main
from dev.fanout_lib.placement import RESERVATION_BYTES, HostReading, NoHeadroom, place
from dev.fanout_lib.resume import resume_command
from dev.fanout_lib.routing import held_paths
from _fanout_fakes import HOST_KEY, fake_tools, labelled_issue, ok

ROOM = f"1\n12884901888\n1\n12884901888\n0\n33554432\n{HOST_KEY}\n"
FULL = f"12884901888\n12884901888\n1\n12884901888\n0\n33554432\n{HOST_KEY}\n"
BOX = "daniel-box"
AGENT_BOX = "claude@daniel-box"
POLICY = "scripts/deploy_tools/land_lib/policy.py"
ROLE = "k8s/roles/sonarr/defaults/main.yml"
AGENT_BRANCH = "worktree-claude+fanout-5"


def _launch(tmp_path, *flags, body="body", answers=None, hosts=(BOX,), **tools_args):
    """Launch issue 5 pinned to daniel-box; the exit code, the fake run and the saved batches."""
    tools, run = fake_tools(
        answers={BOX: ok(ROOM), AGENT_BOX: ok(ROOM)} if answers is None else answers,
        issues=[labelled_issue(5, body)],
        tracked=(POLICY, ROLE),
        agent_hosts=hosts,
        **tools_args,
    )
    argv = ["launch", "--host", BOX, "--batch", "5", *flags]
    code = main([*argv, "--manifest-root", str(tmp_path)], tools)
    return code, run, [b for r in all_runs(tmp_path) for b in r.batches]


def _started_at(run) -> list[str]:
    return [login for login, command, _ in run.host_calls if "worktree add" in command]


def test_an_ordinary_batch_starts_as_the_agent_user_in_its_own_clone(tmp_path):
    code, run, [batch] = _launch(tmp_path, body=f"fix `{ROLE}`")
    assert code == 0 and _started_at(run) == [AGENT_BOX]
    [(_, command, brief)] = [c for c in run.host_calls if "worktree add" in c[1]]
    assert f"git -C {AGENT.checkout} worktree add -b {AGENT_BRANCH} " in command
    assert f"-p Environment=HOME={AGENT.home} " in command
    assert brief and f"git push -u origin {AGENT_BRANCH}" in brief
    assert "You run as the `claude` user" in brief
    assert "findings.py open" not in brief
    assert (batch.host, batch.user, batch.branch) == (BOX, "claude", AGENT_BRANCH)
    [claim] = [c[1] for c in run.calls if c[0] == "findings" and "--continues" in c[1]]
    assert f"--continues {AGENT_BRANCH}" in claim


@pytest.mark.parametrize(
    ("body", "flags", "hosts"),
    [
        (f"fix `{POLICY}`", (), (BOX,)),
        ("rotates `secrets/values/a_token.sops.env`", (), (BOX,)),
        ("## Verify-by\n`uv run pytest -m ui -k jupyter -n0`", (), (BOX,)),
        (f"fix `{ROLE}`", ("--as-operator",), (BOX,)),
        (f"fix `{ROLE}`", (), ("daniel-server",)),
    ],
    ids=["approval path", "secret", "ui marker", "--as-operator", "not an agent host"],
)
def test_a_batch_the_agent_user_may_not_run_starts_as_the_operator(
    tmp_path, body, flags, hosts
):
    code, run, [batch] = _launch(tmp_path, *flags, body=body, hosts=hosts)
    assert code == 0 and _started_at(run) == [BOX]
    assert (batch.user, batch.branch) == ("", "worktree-fanout-5")


def test_a_batch_continues_an_open_pr_as_the_account_whose_branch_holds_it(tmp_path):
    _, run, _ = _launch(tmp_path / "a", open_prs=["worktree-fanout-5"])
    assert _started_at(run) == [BOX]
    _, run, _ = _launch(tmp_path / "b", open_prs=[AGENT_BRANCH])
    assert _started_at(run) == [AGENT_BOX]


def test_a_launch_that_would_leave_the_agents_open_pr_behind_is_refused(
    tmp_path, capsys
):
    code, run, batches = _launch(tmp_path, "--as-operator", open_prs=[AGENT_BRANCH])
    assert code != 0 and not batches and not run.host_calls
    assert f"has an open PR on {AGENT_BRANCH}" in capsys.readouterr().err


def test_open_prs_that_cannot_be_read_refuse_the_launch(tmp_path, capsys):
    code, run, _ = _launch(tmp_path, open_prs=None)
    assert code != 0 and not run.host_calls
    assert "could not read the open PRs" in capsys.readouterr().err


def test_an_agent_login_that_fails_never_falls_back_to_the_operators_account(
    tmp_path, capsys
):
    refused = subprocess.CompletedProcess([], 255, "", "ssh: connect: refused")
    code, run, batches = _launch(tmp_path, answers={BOX: ok(ROOM), AGENT_BOX: refused})
    assert code != 0 and not batches and _started_at(run) == []
    assert f"{AGENT_BOX}: headroom read failed (255)" in capsys.readouterr().err


def test_a_batch_is_placed_on_the_room_of_the_account_it_runs_as(tmp_path):
    """The operator's login plane has room here and the agent's has none."""
    code, _, _ = _launch(tmp_path, answers={BOX: ok(ROOM), AGENT_BOX: ok(FULL)})
    assert code != 0


def test_a_hosts_room_is_spent_once_however_many_accounts_its_batches_run_as():
    """Each account's reading reports the same host's room, which holds one more batch here."""
    cap = 13 * RESERVATION_BYTES
    readings = [
        HostReading("h", cap, cap - RESERVATION_BYTES, None, 0, 0, user=user)
        for user in ("", "claude")
    ]
    users = {"1": "", "2": "claude"}

    def user_of(batch, _host):
        return users[batch]

    assert place(["2"], readings, user_of=user_of) == [("2", "h")]
    with pytest.raises(NoHeadroom):
        place(["1", "2"], readings, user_of=user_of)


def test_both_accounts_batches_count_against_one_hosts_live_cap(tmp_path):
    standing = [
        Batch(f"{n}", BOX, "/w", "b", "u", [n], "t", user=user)
        for n, user in enumerate(["", "", "", "claude", "claude", "claude"], start=91)
    ]
    save(Manifest("20260101T000010Z", "o", standing), root=tmp_path)
    code, run, _ = _launch(tmp_path)
    assert code != 0 and _started_at(run) == []


def test_status_and_stop_reach_a_batch_through_its_own_account(tmp_path, capsys):
    standing = [
        Batch("91", BOX, "/w", "b", "u1", [91], "t"),
        Batch("92", BOX, "/w", "b", "u2", [92], "t", user="claude"),
    ]
    save(Manifest("20260101T000010Z", "o", standing), root=tmp_path)
    tools, run = fake_tools(answers={BOX: ok(""), AGENT_BOX: ok("")})
    main(["status", "20260101T000010Z", "--manifest-root", str(tmp_path)], tools)
    assert [(login, "u2" in command) for login, command, _ in run.host_calls] == [
        (AGENT_BOX, True),
        (BOX, False),
    ]
    assert f"92 on {AGENT_BOX}" in capsys.readouterr().out
    run.calls.clear()
    main(["stop", "20260101T000010Z", "92", "--manifest-root", str(tmp_path)], tools)
    assert run.host_calls[0][0] == AGENT_BOX


@pytest.mark.parametrize("command", ["clean", "abandon"])
def test_a_batchs_tree_is_removed_from_its_own_accounts_clone(tmp_path, command):
    b = Batch("92", BOX, "/w", "b", "u2", [92], "t", user="claude")
    save(Manifest("20260101T000010Z", "o", [b]), root=tmp_path)
    tools, run = fake_tools(answers={AGENT_BOX: ok("removed: /w (abandoned)\n")})
    batch = ["92"] if command == "abandon" else []
    root = ["--manifest-root", str(tmp_path)]
    assert main([command, "20260101T000010Z", *batch, *root], tools) == 0
    [(login, remote, _)] = run.host_calls
    assert login == AGENT_BOX and OWN.checkout not in remote
    assert f"git -C {AGENT.checkout} " in remote


def test_a_resumed_batch_runs_in_its_own_accounts_worktree():
    b = Batch("92", BOX, "/w", "b", "u2", [92], "t", user="claude")
    command = resume_command(b)
    assert f"{AGENT.checkout}/.claude/worktrees/fanout-92" in command
    assert f"-p Environment=HOME={AGENT.home} " in command
    assert OWN.checkout not in command


def test_a_manifest_naming_an_unknown_user_is_refused():
    with pytest.raises(ValueError, match="no fan-out account is called 'root'"):
        Batch("1", BOX, "/w", "b", "u", [1], "t", user="root")


def test_the_held_paths_are_the_landers_list_and_the_fanouts_own():
    approvals = "hosts/components/claude-code/templates/claude-land-approval-paths.j2"
    held = [approvals, POLICY, ".github/workflows/ci.yml"]
    assert held_paths([ROLE, *held]) == held
