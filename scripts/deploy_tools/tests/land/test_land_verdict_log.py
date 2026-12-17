"""The per-user record of landing verdicts that `probe.py landing-verdicts` reads.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_verdict_log.py
"""

from deploy_tools.land_lib import verdict_log


def test_a_missing_file_is_no_records(tmp_path):
    assert verdict_log.latest(tmp_path / "absent.jsonl") == []


def test_the_file_is_trimmed_to_the_newest_records(tmp_path):
    path = tmp_path / "landing-verdicts.jsonl"
    for pr in range(7):
        verdict_log.record(
            str(pr), 0, f"VERDICT: settled (PR #{pr})", path=path, keep=3
        )
    assert len(path.read_text().splitlines()) == 3
    assert {e["pr"] for e in verdict_log.latest(path)} == {"4", "5", "6"}


def test_the_env_var_overrides_the_default_path(tmp_path, monkeypatch):
    # The deploy-tools conftest sets this name literally to keep landings out of the real file.
    assert verdict_log.PATH_ENV == "LAND_VERDICT_LOG"
    monkeypatch.setenv(verdict_log.PATH_ENV, str(tmp_path / "x.jsonl"))
    assert verdict_log.default_path() == tmp_path / "x.jsonl"
    monkeypatch.delenv(verdict_log.PATH_ENV)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert verdict_log.default_path() == tmp_path / "homelab" / "landing-verdicts.jsonl"


def test_a_record_reads_back_with_its_cause(tmp_path):
    path = tmp_path / "landing-verdicts.jsonl"
    verdict_log.record("8", 1, "VERDICT: refused (PR #8)", "pr-closed", path=path)
    assert [e["cause"] for e in verdict_log.latest(path)] == ["pr-closed"]


def test_a_line_without_a_cause_reads_as_no_cause():
    text = '{"pr": "9", "at": 1, "rc": 1, "line": "VERDICT: refused (PR #9)"}\n'
    assert [e["cause"] for e in verdict_log.parse(text)] == [""]
