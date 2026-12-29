"""Each fan-out `claude -p` carries its session kind and batch as OTEL resource attributes.

Run: uv run pytest scripts/dev/tests/fanout_review/test_fanout_review_otel.py
"""

import json

from _review_fakes import _pipeline, _report, fixed_review


def _raw_claude_calls(tmp_path, reports, monkeypatch, settings=None):
    # The user's settings are read from here, never from the real home.
    config = tmp_path / "claude-config"
    config.mkdir()
    (config / "settings.json").write_text(json.dumps(settings or {}))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    monkeypatch.delenv("OTEL_RESOURCE_ATTRIBUTES", raising=False)
    pipeline, run = _pipeline(tmp_path, reports)
    raw = []

    def recording(argv, stdin):
        raw.append(argv)
        return run(argv, stdin)

    pipeline.run = recording
    pipeline.run_all()
    return [argv for argv in raw if "claude" in argv]


def test_every_phase_names_its_batch_and_phase(tmp_path, monkeypatch):
    calls = _raw_claude_calls(tmp_path, fixed_review(), monkeypatch)
    assert [argv[:2] for argv in calls] == [
        [
            "env",
            "OTEL_RESOURCE_ATTRIBUTES=session.kind=fanout-review,"
            f"fanout.batch=1345,fanout.phase={phase}",
        ]
        for phase in ("implement", "review", "fix", "review-delta")
    ]
    assert all(argv[2] == "claude" for argv in calls)


def test_a_user_settings_value_cannot_displace_the_batch_labels(tmp_path, monkeypatch):
    """Claude Code applies a settings `env` over the process env, replacing the string."""
    calls = _raw_claude_calls(
        tmp_path,
        [_report("needs input: CI is red")],
        monkeypatch,
        settings={"env": {"OTEL_RESOURCE_ATTRIBUTES": "process.owner=claude"}},
    )
    wanted = (
        "process.owner=claude,session.kind=fanout-review,"
        "fanout.batch=1345,fanout.phase=implement"
    )
    assert calls[0][1] == f"OTEL_RESOURCE_ATTRIBUTES={wanted}"
    settings = json.loads(calls[0][calls[0].index("--settings") + 1])
    assert settings["env"]["OTEL_RESOURCE_ATTRIBUTES"] == wanted
    assert settings["env"]["OTEL_RESOURCE_ATTRIBUTES"] == wanted
