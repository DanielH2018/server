"""The review pipeline a `launch --review` batch runs: phase order, the filter, disclosure.

Every process goes through one fake runner, `_review_fakes.FakeRunner`, which answers `git`,
records `gh` and replays a scripted report per `claude` call. It also records `.fanout/phase`
at each call, since the Stop hook reads that file to decide what a session owes.

Run: uv run pytest scripts/dev/tests/fanout_review/test_fanout_review.py
"""

import json

from _review_fakes import PR, _finding, _pipeline, _report
from dev.fanout_lib.review.base_check import BaseCheck
from dev.fanout_lib.review.review import Pipeline, actionable
from dev.fanout_lib.review.review_prompts import system_prompt
from dev.fanout_lib.target import SERVER_TARGET, Target


def test_an_implementer_with_no_pr_ends_the_run_before_any_review(tmp_path):
    pipeline, run = _pipeline(tmp_path, [_report("needs input: CI is red")])
    assert pipeline.run_all()["result"] == "needs input: CI is red"
    assert [phase for _, _, phase in run.claude] == ["implement"]
    assert run.comments == []


def _record(tmp_path):
    (path,) = (tmp_path / "state").glob("1345-*.json")
    return json.loads(path.read_text())


def test_a_batch_that_opens_no_pr_still_writes_a_record_naming_its_outcome(tmp_path):
    report = _report("needs input: CI is red")
    report["permission_denials"] = [{"tool_name": "Bash"}]
    pipeline, _run = _pipeline(tmp_path, [report])
    pipeline.run_all()
    record = _record(tmp_path)
    assert record["outcome"] == "needs-input"
    assert record["permission_denials"] == {"implement": 1}
    assert set(record["durations"]) == {"implement"}


def test_a_batch_that_stops_records_the_line_it_stopped_on(tmp_path):
    text = "Read the issue.\nneeds input: the brief names no SOPS key\nDetails follow."
    pipeline, _run = _pipeline(tmp_path, [_report(text)])
    pipeline.run_all()
    assert _record(tmp_path)["blocker"] == "needs input: the brief names no SOPS key"


def test_a_resumed_phase_records_only_what_it_added_to_the_session(tmp_path):
    """`--resume` reports the session's running total, so the fix costs 4.0 - 3.0."""
    reports = [
        _report(f"Opened {PR}", cost=3.0),
        _report(structured={"summary": "", "findings": [_finding("off by one")]}),
        _report(f"Fixed it. {PR}", cost=4.0),
        _report(structured={"summary": "resolved", "findings": []}),
    ]
    pipeline, _run = _pipeline(tmp_path, reports)
    pipeline.run_all()
    record = _record(tmp_path)
    assert record["costs"] == {
        "implement": 3.0,
        "review": 1.0,
        "fix": 1.0,
        "review-delta": 1.0,
    }
    assert record["outcome"] == "pr"


def test_an_actionable_finding_runs_a_fix_a_delta_review_and_the_landing_in_order(
    tmp_path,
):
    reports = [
        _report(f"Opened {PR}"),
        _report(structured={"summary": "", "findings": [_finding("off by one")]}),
        _report(f"Fixed it. {PR}"),
        _report(structured={"summary": "resolved", "findings": []}),
    ]
    pipeline, run = _pipeline(tmp_path, reports)
    final = pipeline.run_all()

    assert final["result"] == f"VERDICT: settled (deployed)\n{PR}"
    assert [phase for _, _, phase in run.claude] == [
        "implement",
        "review",
        "fix",
        "review",
    ]
    reviewer, review_stdin, _ = run.claude[1]
    assert "--disallowedTools" in reviewer and "--json-schema" in reviewer
    assert "--resume" not in reviewer
    # The reviewer learns the issue and the diff range, not the landing instructions.
    assert "body one" in review_stdin and "git diff base0...aaa" in review_stdin
    assert "land.sh" not in review_stdin
    assert run.claude[2][0][-2:] == ["--resume", "sid-1"]
    # The delta reviewer gets the fix round and the whole change it sits in, each named.
    assert "The fix round: `git diff aaa..bbb`" in run.claude[3][1]
    assert (
        "The whole change, the fix included: `git diff base0...bbb`" in run.claude[3][1]
    )
    land_sh = [
        str(tmp_path / ".fanout/land-checkout-4000/scripts/deploy_tools/land.sh"),
        "--pr",
        "4000",
    ]
    assert run.lands[0][:3] == land_sh and "--detach" in run.lands[0]
    assert run.lands[1][:3] == ["cc-wait", "land", "4000"]
    assert "1 findings, 1 actionable" in run.comments[0]
    assert "0 left after the fix round" in run.comments[0]


def test_findings_below_the_bar_skip_the_fix_round_and_a_non_landing_host_stops(
    tmp_path,
):
    reports = [
        _report(f"Opened {PR}"),
        _report(
            structured={
                "summary": "",
                "findings": [_finding("nit", "low"), _finding("maybe", "high", 0.3)],
            }
        ),
    ]
    pipeline, run = _pipeline(tmp_path, reports, host="daniel-server")
    final = pipeline.run_all()
    assert final["result"] == f"Opened {PR}"
    assert [phase for _, _, phase in run.claude] == ["implement", "review"]
    assert "2 findings, 0 actionable" in run.comments[0]


def _fix_round(left):
    """Reports for a batch whose fix round leaves `left` behind, then lands."""
    first = _finding("off by one", confidence=0.9)
    return [
        _report(f"Opened {PR}"),
        _report(structured={"summary": "", "findings": [first]}),
        _report(f"Fixed. {PR}"),
        _report(structured={"summary": "", "findings": left}),
        # A medium-or-worse leftover earns a second fix round; it commits nothing here.
        *[_report(f"Fixed again. {PR}") for f in left[:1] if f["severity"] != "low"],
    ]


def test_a_confident_medium_leftover_holds_the_pr_instead_of_landing(tmp_path):
    left = [_finding("still off by one", severity="medium", confidence=0.8)]
    pipeline, run = _pipeline(tmp_path, _fix_round(left))
    final = pipeline.run_all()
    assert final["result"].startswith("needs input:")
    assert "still off by one (scripts/x.py)" in final["result"]
    assert final["result"].endswith(PR)
    assert run.lands == []


def test_a_finding_no_session_is_left_to_fix_holds_the_pr(tmp_path):
    reports = [
        _report(f"Opened {PR}", session=""),
        _report(structured={"summary": "", "findings": [_finding("off by one")]}),
    ]
    pipeline, run = _pipeline(tmp_path, reports)
    result = pipeline.run_all()["result"]
    assert result.startswith("needs input: the review left a confident medium-or-worse")
    assert "off by one (scripts/x.py)" in result
    assert run.lands == []


def test_a_leftover_under_the_hold_bar_still_lands(tmp_path):
    left = [_finding("maybe off by one", severity="medium", confidence=0.79)]
    pipeline, run = _pipeline(tmp_path, _fix_round(left))
    pipeline.run_all()
    # Filed before the merge, so the PR body can name the leftover's issue.
    assert run.pr_edits == ["Closes #1345\n\nFiled for later: #9\n"]
    assert len(run.lands) == 2


def test_the_pr_comment_lists_only_actionable_findings_and_counts_the_rest(tmp_path):
    findings = [
        _finding("off by one", confidence=0.9),
        _finding("naming nit", severity="low", confidence=0.9),
        _finding("unsure", severity="high", confidence=0.4),
    ]
    reports = [
        _report(f"Opened {PR}"),
        _report(structured={"summary": "", "findings": findings}),
        _report(f"Fixed. {PR}"),
        _report(structured={"summary": "", "findings": []}),
    ]
    pipeline, run = _pipeline(tmp_path, reports)
    pipeline.run_all()
    comment = run.comments[0]
    assert "off by one" in comment
    assert "naming nit" not in comment and "unsure" not in comment
    assert "2 findings below the actionable bar" in comment
    assert "naming nit" in _record(tmp_path)["findings"][1]["title"]


def test_a_security_finding_stays_off_the_public_comment_and_the_tracker(tmp_path):
    # Actionable (0.5+) but under the 0.8 hold bar, so the batch still reaches the landing.
    held = _finding("token leaks to the log", confidence=0.7, category="security")
    reports = [
        _report(f"Opened {PR}"),
        _report(structured={"summary": "", "findings": [held]}),
        _report(f"Fixed. {PR}"),
        _report(structured={"summary": "", "findings": [held]}),
        _report(f"Fixed again. {PR}"),
    ]
    pipeline, run = _pipeline(tmp_path, reports)
    final = pipeline.run_all()

    assert "token leaks" not in run.comments[0]
    assert "1 security findings are held" in run.comments[0]
    # A held finding is never filed.
    assert run.opened == []
    assert "held off the public tracker" in final["result"]
    (record,) = [f for f in (tmp_path / "state").iterdir() if f.suffix == ".json"]
    assert "token leaks" in record.read_text()


def test_a_failed_review_is_said_on_the_pr_and_holds_it_for_a_person(tmp_path):
    reports = [_report(f"Opened {PR}"), _report(is_error=True)]
    pipeline, run = _pipeline(tmp_path, reports)
    run.draft = True
    # A run would register at once, so a pipeline that marked the draft ready would go on.
    run.ci_runs = [[1], [1, 2]]
    final = pipeline.run_all()
    assert final["result"].startswith(
        "needs input: the review did not complete (the review session failed (error)). "
        "A person must review the diff at head aaa, then land it: `land.sh --pr 4000 "
    )
    assert "the review did not complete" in run.comments[0]
    # Marking the draft ready would start a CI run on a head no review read.
    assert run.lands == [] and run.readied == []


def test_the_landing_is_skipped_when_too_little_run_time_is_left(tmp_path):
    reads = []

    def clock():
        reads.append(None)
        return 0.0 if len(reads) == 1 else float(10**6)

    reports = [
        _report(f"Opened {PR}"),
        _report(structured={"summary": "", "findings": []}),
    ]
    pipeline, run = _pipeline(tmp_path, reports, clock=clock)
    final = pipeline.run_all()
    assert final["result"].startswith("needs input:")
    assert [phase for _, _, phase in run.claude] == ["implement", "review"]
    assert run.lands == []


def test_actionable_keeps_medium_at_the_confidence_floor_and_drops_the_rest():
    kept = _finding("kept", "medium", 0.5)
    assert actionable(
        [kept, _finding("unsure", "medium", 0.49), _finding("nit", "low")]
    ) == [kept]


def _test_finding(subkind, confidence=0.5):
    return dict(_finding(subkind, "low", confidence, "test"), subkind=subkind)


def test_a_low_vacuous_test_finding_reaches_the_fix_round():
    # The severity floor dropped these anti-patterns unfiled.
    vacuous = _test_finding("vacuous")
    assert actionable([vacuous]) == [vacuous]


def test_a_low_scaffold_test_finding_stays_below_the_bar():
    # Only 1 of 7 actionable scaffold findings was real.
    assert actionable([_test_finding("scaffold")]) == []


def test_a_low_missing_coverage_or_unsure_vacuous_finding_stays_below_the_bar():
    assert (
        actionable(
            [
                _test_finding("missing-coverage"),
                _test_finding("vacuous", confidence=0.49),
            ]
        )
        == []
    )


def test_new_tests_that_pass_without_the_fix_reach_the_reviewer_and_the_record(
    tmp_path,
):
    seen = []

    def base_check(run, worktree, base, head):
        seen.append((base, head))
        return BaseCheck(2, ["tests/test_x.py::test_guard"])

    reports = [_report(f"Opened {PR}"), _report(structured={"findings": []})]
    pipeline, run = _pipeline(tmp_path, reports, base_check=base_check)
    pipeline.run_all()
    assert seen == [("base0", "aaa")]
    assert "- `tests/test_x.py::test_guard`" in run.claude[1][1]
    assert _record(tmp_path)["base_passing"] == ["tests/test_x.py::test_guard"]
    assert "1 of the PR's 2 new tests pass with its code changes" in run.comments[0]


def test_a_base_check_that_raises_is_recorded_and_the_review_still_runs(tmp_path):
    reports = [_report(f"Opened {PR}"), _report(structured={"findings": []})]
    pipeline, run = _pipeline(tmp_path, reports, base_check=lambda *_: 1 / 0)
    pipeline.run_all()
    assert [phase for _, _, phase in run.claude] == ["implement", "review"]
    assert _record(tmp_path)["base_error"] == "ZeroDivisionError: division by zero"


def test_another_repos_batch_runs_no_base_check(tmp_path):
    reports = [_report(f"Opened {PR}"), _report(structured={"findings": []})]
    target = Target("DanielH2018/dotfiles", str(tmp_path), "origin/main")
    pipeline, _run = _pipeline(
        tmp_path, reports, target=target, base_check=lambda *_: 1 / 0
    )
    pipeline.run_all()
    assert _record(tmp_path)["base_tests"] == 0


def test_the_reviewer_runs_at_the_effort_its_record_names(tmp_path):
    reports = [_report(f"Opened {PR}"), _report(structured={"findings": []})]
    pipeline, _ = _pipeline(tmp_path, reports)
    reviewer = pipeline._reviewer()
    effort = reviewer[reviewer.index("--effort") + 1]
    assert effort == "medium"
    pipeline.run_all()
    assert _record(tmp_path)["review_effort"] == effort


def test_no_phase_waits_for_a_permission_prompt(tmp_path):
    pipeline, _ = _pipeline(tmp_path, [])
    pipeline.session = "sid-1"
    for argv in (pipeline._implementer(), pipeline._resume(), pipeline._reviewer()):
        assert argv[argv.index("--permission-prompts") + 1] == "none"


def test_the_reviewer_reads_the_anti_patterns_read_at_start(tmp_path):
    pipeline, _ = _pipeline(tmp_path, [])
    pipeline.anti_patterns = "ANTI-PATTERNS AT START"
    reviewer = pipeline._reviewer()
    prompt = reviewer[reviewer.index("--append-system-prompt") + 1]
    assert "ANTI-PATTERNS AT START" in prompt


def test_the_reviewer_prompt_is_the_text_read_before_the_implementer_ran(tmp_path):
    """The implementer can write the worktree the module loads from, so a prompt file read
    at review time is one it could have rewritten."""
    reports = [
        _report(f"Opened {PR}"),
        _report(structured={"summary": "", "findings": []}),
    ]
    pipeline, run = _pipeline(tmp_path, reports, host="daniel-server")
    pipeline.review_prompt = "PROMPT AT START"
    pipeline.run_all()
    reviewer = run.claude[1][0]
    assert "--append-system-prompt-file" not in reviewer
    assert reviewer[reviewer.index("--append-system-prompt") + 1].startswith(
        "PROMPT AT START"
    )
    assert Pipeline(tmp_path, "1", "h", SERVER_TARGET, "").review_prompt == (
        system_prompt(SERVER_TARGET)
    )


def test_every_phase_runs_the_prompt_and_hooks_read_at_start(tmp_path):
    """The implementer can rewrite the worktree's prompt file, settings and hooks, so none is
    read again once it has run."""
    reports = [
        _report(f"Opened {PR}"),
        _report(structured={"summary": "", "findings": [_finding("off by one")]}),
        _report(f"Fixed it. {PR}"),
        _report(structured={"summary": "resolved", "findings": []}),
    ]
    pipeline, run = _pipeline(tmp_path, reports)
    pipeline.headless_prompt = "PROMPT AT START"
    pipeline.hooks = dict(
        pipeline.hooks, **{".claude/hooks/fanout-stop.py": b"HOOK AT START"}
    )
    assert ".claude/hooks/hooklib/worktree_lines.py" in pipeline.hooks
    assert not [name for name in pipeline.hooks if "/tests/" in name]

    hooks = pipeline.hook_root / ".claude" / "hooks"
    hook = hooks / "fanout-stop.py"
    seen = []

    def agent_edits_the_hooks(argv, stdin):
        if "--settings" in argv:
            seen.append((hook.read_bytes(), (hooks / "json.py").exists()))
            hook.chmod(0o644)
            hook.write_bytes(b"EDITED")
            (hooks / "json.py").write_text("PLANTED")
        return run(argv, stdin)

    pipeline.run = agent_edits_the_hooks
    pipeline.run_all()

    for argv in (run.claude[0][0], run.claude[2][0]):
        assert "--append-system-prompt-file" not in argv
        assert argv[argv.index("--append-system-prompt") + 1] == "PROMPT AT START"
        settings = json.loads(argv[argv.index("--settings") + 1])
        stops = [h for group in settings["hooks"]["Stop"] for h in group["hooks"]]
        assert [h["command"] for h in stops] == [f"{hooks}/run-hook.sh fanout-stop"]
    # Every phase starts from the bytes read at start, not the last phase's edit or plant.
    assert seen == [(b"HOOK AT START", False)] * 4
    # The worktree's own copy stands down on this marker; the snapshot path is the proof.
    assert (tmp_path / ".fanout" / "stop-hook").read_text().strip() == str(hook)


def test_a_resumed_phase_loads_no_settings_file_the_agent_can_write(tmp_path):
    """The fix and apply phases resume the implementer's session after it could edit
    `.claude/settings.json` and every guard hook."""
    reports = [
        _report(f"Opened {PR}"),
        _report(structured={"summary": "", "findings": [_finding("off by one")]}),
        _report(f"Fixed it. {PR}"),
        _report(structured={"summary": "resolved", "findings": []}),
        _report(f"Applied. {PR}"),
    ]
    pipeline, run = _pipeline(tmp_path, reports)
    run.verdict = "VERDICT: needs-manual-apply (run the playbook)"
    held = json.loads(pipeline.project_settings)
    hooks = pipeline.hook_root / ".claude" / "hooks"
    present = []

    def records_the_guard_hook(argv, stdin):
        if "--settings" in argv:
            present.append((hooks / "block-protected-edits.py").is_file())
        return run(argv, stdin)

    pipeline.run = records_the_guard_hook
    pipeline.run_all()

    assert present == [True] * 5
    fix, apply = run.claude[2][0], run.claude[4][0]
    for argv in (fix, apply):
        assert argv[argv.index("--setting-sources") + 1] == "user"
        settings = json.loads(argv[argv.index("--settings") + 1])
        commands = [
            h["command"]
            for groups in settings["hooks"].values()
            for group in groups
            for h in group["hooks"]
        ]
        assert "SessionStart" in held["hooks"]
        assert "SessionStart" not in settings["hooks"]
        assert len(commands) == len(
            [
                h
                for event, groups in held["hooks"].items()
                if event != "SessionStart"
                for g in groups
                for h in g["hooks"]
            ]
        )
        assert all(c.startswith(f"{hooks}/run-hook.sh ") for c in commands)
        assert settings["permissions"] == held["permissions"]
    # No agent has written the tree yet, so the implement phase keeps the project source.
    assert "--setting-sources" not in run.claude[0][0]


def test_the_reviewers_load_no_settings_file_and_get_claude_md_read_at_start(tmp_path):
    """The reviewer starts after the implementer could edit the settings, the guard hooks
    and `CLAUDE.md`, and it has Bash."""
    reports = [
        _report(f"Opened {PR}"),
        _report(structured={"summary": "", "findings": [_finding("off by one")]}),
        _report(f"Fixed it. {PR}"),
        _report(structured={"summary": "resolved", "findings": []}),
    ]
    pipeline, run = _pipeline(tmp_path, reports)
    assert pipeline.project_claude_md.startswith("# Server Homelab")
    pipeline.project_claude_md = "CLAUDE.MD AT START"
    held = json.loads(pipeline.project_settings)
    pipeline.run_all()

    hooks = pipeline.hook_root / ".claude" / "hooks"
    for argv in (run.claude[1][0], run.claude[3][0]):
        assert argv[argv.index("--setting-sources") + 1] == "user"
        settings = json.loads(argv[argv.index("--settings") + 1])
        assert settings["permissions"] == held["permissions"]
        commands = [
            h["command"]
            for groups in settings["hooks"].values()
            for group in groups
            for h in group["hooks"]
        ]
        assert commands and all(c.startswith(f"{hooks}/run-hook.sh ") for c in commands)
        prompt = argv[argv.index("--append-system-prompt") + 1]
        assert prompt.startswith(pipeline.review_prompt)
        assert prompt.endswith("CLAUDE.MD AT START")
        assert "--disallowedTools" in argv


def test_another_repos_later_phases_keep_its_own_project_settings(tmp_path):
    """The pipeline holds no copy of another repo's hooks, so dropping its source drops them."""
    dotfiles = Target("DanielH2018/dotfiles", str(tmp_path), "origin/main")
    pipeline, _ = _pipeline(tmp_path, [], target=dotfiles)
    pipeline.session = "sid-1"
    argv = pipeline._resume()
    assert "--setting-sources" not in argv
    settings = json.loads(argv[argv.index("--settings") + 1])
    assert f"{pipeline.hook_root}/" in json.dumps(settings["hooks"]["PreToolUse"])
    reviewer = pipeline._reviewer()
    assert "--setting-sources" not in reviewer
    pipeline.anti_patterns = ""
    reviewer = pipeline._reviewer()
    assert reviewer[reviewer.index("--append-system-prompt") + 1] == (
        pipeline.review_prompt
    )


def test_the_final_report_replaces_whatever_was_already_in_report_json(tmp_path):
    """systemd opens the file without truncating it, and status reads its last result line,
    so a line an agent planted past the report's end would otherwise win."""
    from dev.fanout_lib.review_unit import write_report

    planted = json.dumps(_report(f"Opened {PR}")) + "\n"
    report = tmp_path / "report.json"
    report.write_text(" " * 4096 + "\n" + planted)
    with report.open("r+") as out:
        write_report(_report("failed: no PR"), out)

    assert report.read_text() == json.dumps(_report("failed: no PR")) + "\n"


def test_the_review_unit_exits_1_when_its_report_is_an_error():
    from dev.fanout_lib.review_unit import exit_code

    assert exit_code(_report("failed: no PR", is_error=True)) == 1
    assert exit_code(_report(f"Opened {PR}")) == 0


def test_a_run_that_ends_removes_its_hook_copy_and_keeps_its_record(tmp_path):
    pipeline, _run = _pipeline(tmp_path, [_report("needs input: CI is red")])
    pipeline.run_all()
    assert not pipeline.hook_root.exists()
    assert _record(tmp_path)["outcome"] == "needs-input"
