"""Which phases skip the repo's static tests at commit: a daniel-server implementer's alone.

Run: uv run pytest scripts/dev/tests/fanout_review/test_fanout_commit_skips.py
"""

import json
import tomllib

import pytest
from _review_fakes import PR, _finding, _pipeline, _report

from dev.fanout_lib.target import SERVER_TARGET, Target
from lib.repo_paths import REPO

DOTFILES = Target("DanielH2018/dotfiles", "/srv/dotfiles", "origin/main")


def _static_test_ids():
    config = tomllib.loads((REPO / "prek.toml").read_text())
    ids = [hook["id"] for repo in config["repos"] for hook in repo["hooks"]]
    return [i for i in ids if i.startswith("static-ratchet-tests")]


def _skips(tmp_path, host, target):
    """The hook ids each `claude` call of a batch with a fix round skips, by phase."""
    reports = [
        _report(f"Opened {PR}"),
        _report(structured={"summary": "", "findings": [_finding("off by one")]}),
        _report(f"Fixed it. {PR}"),
        _report(structured={"summary": "resolved", "findings": []}),
    ]
    pipeline, run = _pipeline(tmp_path, reports, host=host, target=target)
    pipeline.run_all()
    assert len(run.claude) == 4
    skips = []
    for argv, _, phase in run.claude:
        env = json.loads(argv[argv.index("--settings") + 1])["env"]
        skips.append((phase, env.get("SKIP")))
    return skips


def test_only_the_implementer_on_daniel_server_skips_the_static_tests(tmp_path):
    ids = _static_test_ids()
    assert "static-ratchet-tests-python" in ids
    (first, *later) = _skips(tmp_path, "daniel-server", SERVER_TARGET)
    assert first == ("implement", ",".join(ids))
    assert [skip for _, skip in later] == [None, None, None]


@pytest.mark.parametrize(
    ("host", "target"),
    [("daniel-box", SERVER_TARGET), ("daniel-server", DOTFILES)],
    ids=["daniel-box", "another-repo"],
)
def test_every_other_batch_keeps_every_hook(tmp_path, host, target):
    assert {skip for _, skip in _skips(tmp_path, host, target)} == {None}
