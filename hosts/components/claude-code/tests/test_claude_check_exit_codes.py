"""Each Python check's exit code says whether its verdict was written, not what the verdict was.

A failed unit pages SystemdUnitsFailed beside the check's own alert, so a DOWN exits 0.
"""

import json

import claude_dotfiles_mirror
import claude_guardrail_ack
import pytest
from _host_packages import installed_check_list

CHECKS = [claude_dotfiles_mirror, claude_guardrail_ack]


@pytest.fixture(params=CHECKS, ids=lambda check: check.CHECK)
def check(request, tmp_path, monkeypatch):
    """One check whose run fails, with its config, credential and textfile directory in place."""
    (tmp_path / "discord_webhook").write_text("https://discord.example/webhook")
    (tmp_path / "config.json").write_text(json.dumps({"state_dir": str(tmp_path)}))
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    monkeypatch.setenv("TEXTFILE_DIR", str(tmp_path))
    monkeypatch.setenv("CHECK_LIST", installed_check_list(tmp_path))
    monkeypatch.setattr(request.param, "run", lambda *_: (False, "it failed"))
    return request.param


def test_a_down_verdict_exits_0(check, tmp_path):
    assert check.main(["check", str(tmp_path / "config.json")]) == 0
    prom = (tmp_path / f"{check.CHECK}.prom").read_text()
    assert f'homelab_check_success{{check="{check.CHECK}"}} 0\n' in prom


def test_a_verdict_that_cannot_be_written_raises(check, tmp_path, monkeypatch):
    monkeypatch.setenv("TEXTFILE_DIR", str(tmp_path / "absent"))
    with pytest.raises(FileNotFoundError):
        check.main(["check", str(tmp_path / "config.json")])
