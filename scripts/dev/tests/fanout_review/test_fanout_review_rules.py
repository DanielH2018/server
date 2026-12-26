"""A held fan-out phase gets `.claude/rules/` text, because `--setting-sources user` drops it.

Run: uv run pytest scripts/dev/tests/fanout_review/test_fanout_review_rules.py
"""

from _review_fakes import PR, _phases, _pipeline, _report


def test_a_range_touching_secrets_puts_the_secrets_rule_in_the_reviewers_prompt(
    tmp_path,
):
    reports = [_report(f"Opened {PR}"), _report(structured={"findings": []})]
    pipeline, run = _pipeline(tmp_path, reports)
    run.changed_paths = ["secrets/x.yml"]
    pipeline.run_all()
    assert _phases(run) == ["implement", "review"]
    argv = run.claude[1][0]
    prompt = argv[argv.index("--append-system-prompt") + 1]
    assert pipeline.rules["secrets.md"][1] in prompt
