"""The file-level collision check: two batches citing one file are refused at launch."""

from dev.fanout_lib.place import main
from _fanout_fakes import HEADROOM, fake_tools, labelled_issue, ok

# The shape: three issues under one domain label, two batches, one shared script.
ALERTS = "scripts/diagnostics/probe_lib/alerts.py"
ISSUES = [
    labelled_issue(1780, "bridge", body=f"`{ALERTS}` and k8s/roles/monitor-bridge/"),
    labelled_issue(1784, "discord", body="k8s/roles/monitor-bridge/defaults/main.yml"),
    labelled_issue(1782, "probe", body=f'  File "{ALERTS}", line 336, in run_alerts'),
]


def _launch(tools, tmp_path, *args):
    where = ["--host", "daniel-box", "--manifest-root", str(tmp_path)]
    return main(["launch", *args, *where], tools)


def test_launch_refuses_two_batches_that_cite_one_file_before_any_ssh(tmp_path, capsys):
    tools, run = fake_tools(answers={"daniel-box": ok(HEADROOM)}, issues=ISSUES)
    assert _launch(tools, tmp_path, "--batch", "1780,1784", "--batch", "1782") == 1
    assert not run.calls
    err = capsys.readouterr().err
    assert f"batches 1780-1784, 1782 all cite {ALERTS}" in err
    assert f"regroup them into one batch, or pass --allow-shared-file {ALERTS}" in err
    assert not list(tmp_path.glob("*.json"))


def test_launch_resolves_a_bare_filename_against_the_tools_tracked_files(
    tmp_path, capsys
):
    script = "scripts/diagnostics/probe_lib/no_such_probe.py"
    issues = [
        labelled_issue(1, "a", body=f"`{script}`"),
        labelled_issue(2, "b", body="`no_such_probe.py`"),
    ]
    tools, run = fake_tools(
        answers={"daniel-box": ok(HEADROOM)}, issues=issues, tracked={script}
    )
    assert _launch(tools, tmp_path, "--batch", "1", "--batch", "2") == 1
    assert not run.calls
    assert f"batches 1, 2 all cite {script}" in capsys.readouterr().err


def test_launch_proceeds_when_the_shared_script_is_grouped_into_one_batch(tmp_path):
    tools, run = fake_tools(answers={"daniel-box": ok(HEADROOM)}, issues=ISSUES)
    assert _launch(tools, tmp_path, "--batch", "1780,1782", "--batch", "1784") == 0
    assert [c for c in run.calls if "worktree add" in c[1]]


def test_allow_shared_file_excuses_the_named_file_only(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("sys.argv", ["fanout.py"])
    doc = "docs/claude/claude-tooling.md"
    issues = [labelled_issue(n, "t", body=f"`{ALERTS}` and `{doc}`") for n in (1, 2)]
    argv = ("--batch", "1", "--batch", "2", "--allow-shared-file", doc)
    tools, run = fake_tools(answers={"daniel-box": ok(HEADROOM)}, issues=issues)
    assert _launch(tools, tmp_path, *argv) == 1
    err = capsys.readouterr().err
    # One run prints both, under argparse's prefix rather than a hand-written `launch:`.
    assert f"fanout.py: warning: batches 1, 2 all cite {doc} — allowed by" in err
    assert f"fanout.py: error: batches 1, 2 all cite {ALERTS} — two agents" in err
    assert not run.calls

    tools, run = fake_tools(answers={"daniel-box": ok(HEADROOM)}, issues=issues)
    assert _launch(tools, tmp_path, *argv, "--allow-shared-file", ALERTS) == 0
    assert [c for c in run.calls if "worktree add" in c[1]]


def test_launch_refuses_a_batch_holding_a_fanout_tooling_issue_before_any_ssh(
    tmp_path, capsys
):
    tooling = labelled_issue(3959, "tooling", body="`fanout_place.py launch` refuses")
    tools, run = fake_tools(
        answers={"daniel-box": ok(HEADROOM)}, issues=[*ISSUES, tooling]
    )
    assert _launch(tools, tmp_path, "--batch", "1784,3959") == 1
    assert not run.calls
    err = capsys.readouterr().err
    assert "batch 1784-3959: #3959 cites the fan-out tooling (fanout_place.py)" in err
    assert not list(tmp_path.glob("*.json"))
