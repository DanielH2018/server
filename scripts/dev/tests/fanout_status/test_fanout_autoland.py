"""`fanout.py land-server`: what each pass rules about a finished daniel-server batch's open PR.

The review record comes over the transport fake (`FakeRun`) and the open PRs from a table, so a
test reads the line the pass printed.

Run: uv run pytest scripts/dev/tests/fanout_status/test_fanout_autoland.py
"""

import json
import subprocess
from pathlib import Path

import pytest
from _fanout_fakes import fake_tools
from _review_fakes import PR, _finding, _pipeline, _report

from dev.fanout_lib import autoland, own_surface
from dev.fanout_lib.autoland import Boundaries
from dev.fanout_lib.lander_read import ELIGIBLE

HEAD = "a" * 40
CLEAN_BODY = "## What changed, and why\n\nFixes it.\n\n## Verification\n\n**Check after the deploy:** none\n"


def _record(number=5001, **over):
    rec = {
        "file": f"{number}-20261018T010000Z.json",
        "batch": str(number),
        "pr": f"https://github.com/DanielH2018/server/pull/{number}",
        "outcome": "pr",
        "review_error": "",
        "reviewed": True,
        "ci_gate": "passed",
        "remaining": 0,
        "head": HEAD,
    }
    return {**rec, **over}


def _pr(number=5001, **over):
    pr = {
        "number": number,
        "isCrossRepository": False,
        "headRefName": f"worktree-fanout-{number}",
        "headRefOid": HEAD,
        "baseRefName": "master",
        "author": {"login": "DanielH2018"},
        "body": CLEAN_BODY,
        "files": [{"path": "k8s/roles/sonarr/defaults/main.yml"}],
    }
    return {**pr, **over}


class _Pass:
    """One pass over `records` and `prs`, with its printed lines and its sweeps recorded."""

    def __init__(self, records, prs, ssh=None):
        answer = ssh or subprocess.CompletedProcess([], 0, json.dumps(records), "")
        self.tools, self.ssh = fake_tools(answers={autoland.SERVER_HOST: answer})
        self.swept = []
        self.boundaries = Boundaries(
            tools=self.tools,
            open_prs=lambda: prs,
            clean=lambda tools, open_branches, out: self.swept.append(open_branches),
            logins=(autoland.SERVER_HOST,),
        )
        self.lines = []

    def run(self, tmp_path, **kw):
        rc, self.ruled = autoland.run(
            self.boundaries, tmp_path / "state", out=self.lines.append, **kw
        )
        return rc, "\n".join(self.lines)


def test_a_clean_batchs_pr_is_ruled_eligible_for_its_coordinator(tmp_path):
    rc, text = _Pass([_record()], [_pr()]).run(tmp_path)
    assert rc == 0
    assert f"#5001 batch 5001: {ELIGIBLE}" in text


@pytest.mark.parametrize(
    ("rec", "reason"),
    [
        ({"remaining": 2}, "2 findings remain after the fix round"),
        ({"reviewed": False}, "the review did not complete"),
        (
            {"review_error": "the review session failed (x)"},
            "the review did not complete",
        ),
        ({"outcome": "needs-input"}, "the batch ended 'needs-input'"),
        ({"ci_gate": "no verdict: WAIT: pending"}, "the CI gate did not pass"),
        ({"head": ""}, "the record names no reviewed head"),
    ],
)
def test_a_record_that_does_not_show_a_clean_review_is_ineligible(
    tmp_path, rec, reason
):
    run = _Pass([_record(**rec)], [_pr()])
    _, text = run.run(tmp_path)
    assert f"ineligible, {reason}" in text


def test_a_no_review_batch_leaves_no_record_and_is_not_named(tmp_path):
    # `--no-review` runs no pipeline, so nothing writes a record; the open PR is not a candidate.
    run = _Pass([], [_pr()])
    _, text = run.run(tmp_path)
    assert "0 still open" in text


def test_an_unchecked_operator_box_is_ineligible_and_the_templates_deploy_boxes_are_not(
    tmp_path,
):
    held = "## Before merge\n- [ ] Operator ran the dry run\n"
    run = _Pass(
        [_record(5001), _record(5002)],
        [_pr(5001, body=held), _pr(5002, body=CLEAN_BODY)],
    )
    _, text = run.run(tmp_path)
    assert f"#5002 batch 5002: {ELIGIBLE}" in text
    assert "ineligible, an unchecked box under 'Before merge'" in text


@pytest.mark.parametrize("phrase", ["needs input: the reviewer", "DO NOT MERGE yet"])
def test_text_saying_the_pr_needs_input_holds_it(tmp_path, phrase):
    run = _Pass([_record()], [_pr(body=f"{CLEAN_BODY}\n{phrase}")])
    _, text = run.run(tmp_path)
    assert ": ineligible, " in text


def test_a_head_that_moved_since_the_review_is_ineligible(tmp_path):
    run = _Pass([_record()], [_pr(headRefOid="b" * 40)])
    _, text = run.run(tmp_path)
    assert "the head moved since the review (aaaaaaaa -> bbbbbbbb)" in text


@pytest.mark.parametrize(
    "over",
    [
        {"headRefName": "worktree-fanout-9999"},
        {"baseRefName": "other"},
        {"author": {"login": "someone"}},
        {"files": [{"path": "scripts/deploy_tools/land_lib/policy.py"}]},
        {"files": [{"path": "hosts/components/claude-code/component.yml"}]},
    ],
)
def test_a_pr_that_is_not_the_batchs_own_clean_pr_is_ineligible(tmp_path, over):
    _, text = _Pass([_record()], [_pr(**over)]).run(tmp_path)
    assert ": ineligible, " in text


@pytest.mark.parametrize(
    "path",
    [
        "scripts/deploy_tools/await_ci.py",
        "scripts/lib/git.py",
        "scripts/dev/fanout_lib/autoland.py",
        ".github/workflows/ci.yml",
        ".claude/settings.json",
        "hosts/components/claude-code/component.yml",
        "secrets/values/a_token.sops.env",
        "uv.lock",
    ],
)
def test_a_pr_touching_the_landing_paths_own_surface_is_ineligible_with_that_reason(
    tmp_path, path
):
    run = _Pass([_record()], [_pr(files=[{"path": path}])])
    _, text = run.run(tmp_path)
    assert "ineligible, it changes the lander's own surface" in text


def test_a_held_pr_with_no_ci_gate_is_ruled_on_the_landers_surface():
    """The review pipeline leaves such a PR a draft for a person, so it has no CI gate."""
    rec = _record(ci_gate="")
    pr = _pr(files=[{"path": "scripts/deploy_tools/land.sh"}])
    assert autoland.problems(rec, pr).startswith("it changes the lander's own surface")


PYPROJECT = """\
[project]
dependencies = ["pyyaml"]

[tool.pytest.ini_options]
testpaths = ["scripts"]
addopts = "-n auto"
"""


def _served(old, new):
    """The reader a run uses for the merge base's `pyproject.toml` and the head's."""
    return lambda head: (old, new)


@pytest.mark.parametrize(
    ("new", "lands"),
    [
        (PYPROJECT.replace('["scripts"]', '["scripts", "hosts/new/tests"]'), True),
        (PYPROJECT.replace('"pyyaml"', '"pyyaml", "requests"'), False),
        (PYPROJECT.replace("-n auto", "-n 4"), False),
        (PYPROJECT + "\n[tool.uv]\npackage = false\n", False),
        (PYPROJECT.replace('["scripts"]', "[1]"), False),
    ],
    ids=[
        "testpaths",
        "dependency",
        "other-key-in-table",
        "other-table",
        "bad-testpaths",
    ],
)
def test_pyproject_is_judged_by_what_changed_in_it(new, lands):
    assert own_surface.testpaths_only(HEAD, _served(PYPROJECT, new)) is lands


def test_a_pyproject_that_cannot_be_read_or_parsed_holds():
    assert own_surface.testpaths_only(HEAD, _served(PYPROJECT, "not [ toml")) is False

    def unreachable(head):
        raise subprocess.CalledProcessError(1, ["gh"], stderr="HTTP 502")

    assert own_surface.testpaths_only(HEAD, unreachable) is False


@pytest.mark.parametrize(
    ("files", "lands"),
    [
        (["pyproject.toml", "scripts/dev/tests/test_x.py"], True),
        (["pyproject.toml", "uv.lock"], False),
        ([".claude/skills/deploy/SKILL.md"], False),
        ([".claude/hooks/guard.py"], False),
    ],
)
def test_the_narrowed_pyproject_hold_passes_only_its_own_diff(tmp_path, files, lands):
    run = _Pass([_record()], [_pr(files=[{"path": f} for f in files])])
    run.boundaries.testpaths_only = lambda head: True
    _, text = run.run(tmp_path)
    assert (ELIGIBLE in text) is lands


def test_a_pyproject_change_that_is_not_testpaths_only_holds_with_that_reason(tmp_path):
    run = _Pass([_record()], [_pr(files=[{"path": "pyproject.toml"}])])
    run.boundaries.testpaths_only = lambda head: False
    _, text = run.run(tmp_path)
    assert "ineligible, it changes the lander's own surface: pyproject.toml" in text


def test_the_run_reads_daniel_server_over_exactly_one_ssh_call(tmp_path):
    batch = [_record(n) for n in (5001, 5002, 5003, 5004)]
    run = _Pass(batch, [_pr(n) for n in (5001, 5002, 5003, 5004)])
    run.run(tmp_path)
    hosts = [host for host, *_ in run.ssh.host_calls]
    assert hosts == [autoland.SERVER_HOST]
    assert run.ssh.host_calls[0][1] == "python3 -I -"
    assert run.ssh.host_calls[0][2] == autoland.READER


def test_an_unreadable_daniel_server_is_a_logged_line_and_exit_zero(tmp_path):
    down = subprocess.CompletedProcess([], 255, "", "ssh: connect: refused")
    run = _Pass([], [_pr()], ssh=down)
    rc, text = run.run(tmp_path)
    assert rc == 0
    assert "daniel-server records unreadable, its PRs not judged: exit 255" in text


def test_each_logins_records_are_judged_when_another_login_is_unreadable(tmp_path):
    down = subprocess.CompletedProcess([], 255, "", "ssh: connect: refused")
    run = _Pass([_record()], [_pr()])
    run.boundaries.logins = ("claude@daniel-box", autoland.SERVER_HOST)
    run.ssh.answers["claude@daniel-box"] = down
    gauge = tmp_path / "waits.prom"
    _, text = run.run(tmp_path, gauge=gauge)
    assert "claude@daniel-box records unreadable" in text
    assert f"#5001 batch 5001: {ELIGIBLE}" in text
    # A gauge from half the records would clear the other half's alert.
    assert not gauge.exists()


def test_an_unreadable_github_exits_one(tmp_path):
    run = _Pass([_record()], [])

    def broken():
        raise subprocess.CalledProcessError(1, ["gh"], stderr="bad credentials")

    run.boundaries.open_prs = broken
    rc, text = run.run(tmp_path)
    assert rc == 1
    assert "GitHub unreadable" in text


def test_a_dry_run_judges_and_sweeps_nothing(tmp_path):
    run = _Pass([_record()], [_pr()])
    _, text = run.run(tmp_path, dry_run=True)
    assert run.swept == []
    assert ELIGIBLE in text


def test_a_pass_sweeps_landed_worktrees_passing_over_open_pr_branches(tmp_path):
    """The lander's timer is what runs `clean` with no operator behind it."""
    run = _Pass([_record()], [_pr(5001), _pr(5002)])
    run.run(tmp_path)
    assert run.swept == [frozenset({"worktree-fanout-5001", "worktree-fanout-5002"})]


def test_the_sweep_runs_once_per_interval(tmp_path):
    run = _Pass([], [_pr()])
    now = [1_000_000.0]
    run.boundaries.clock = lambda: now[0]
    run.run(tmp_path)
    now[0] += autoland.CLEAN_INTERVAL_S - 1
    run.run(tmp_path)
    assert len(run.swept) == 1
    now[0] += 1
    run.run(tmp_path)
    assert len(run.swept) == 2


def test_the_newest_record_of_a_pr_decides(tmp_path):
    old = _record(file="5001-20261017T010000Z.json", remaining=3)
    new = _record(file="5001-20261018T010000Z.json")
    assert autoland.newest_per_pr([new, old])[5001] is new
    assert autoland.newest_per_pr([old, new])[5001] is new


def test_the_timer_command_is_a_fanout_subcommand():
    assert Path(autoland.__file__).name == "autoland.py"
    from dev.fanout import MODULES

    assert MODULES["land-server"] == "dev.fanout_lib.autoland"


def test_the_record_names_the_head_the_last_reviewer_read(tmp_path):
    """`autoland.problems` vouches for a PR only at this head."""
    clean = [
        _report(f"Opened {PR}"),
        _report(structured={"summary": "", "findings": []}),
    ]
    (tmp_path / "first").mkdir()
    pipeline, _run = _pipeline(tmp_path / "first", clean)
    pipeline.run_all()
    (first,) = (tmp_path / "first" / "state").glob("1345-*.json")
    assert json.loads(first.read_text())["head"] == "aaa"

    fixed = [
        _report(f"Opened {PR}"),
        _report(structured={"summary": "", "findings": [_finding("off by one")]}),
        _report(f"Fixed it. {PR}"),
        _report(structured={"summary": "resolved", "findings": []}),
    ]
    (tmp_path / "second").mkdir()
    pipeline, _run = _pipeline(tmp_path / "second", fixed)
    pipeline.run_all()
    (second,) = (tmp_path / "second" / "state").glob("1345-*.json")
    assert json.loads(second.read_text())["head"] == "bbb"
