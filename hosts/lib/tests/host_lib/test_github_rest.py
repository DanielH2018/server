import hashlib
import http.client
import io
import json
import subprocess
from pathlib import Path

import _host_packages
import github_rest
import pytest
from _checkout_package import render_daniel_box
from _reconcile_size import imported_modules
from gh_quota import Ledger


GH_QUOTA_FILE = Path(__file__).parents[3] / "components/gh-quota/files/gh_quota.py"


@pytest.fixture(autouse=True)
def _checkout_gh_quota(monkeypatch):
    """Load the checkout's ledger module, never the copy installed at /usr/lib/homelab."""
    monkeypatch.setenv("GH_QUOTA_MODULE", str(GH_QUOTA_FILE))


# The anonymous limit is 60/hour per source IP, shared by every caller, so each rule is an
# accept/reject pair.


def _gh(returncode: int, stdout: str) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], returncode, stdout)


def test_github_token_from_the_source_wins_without_running_gh():
    def never(*_a, **_k):
        raise AssertionError("gh must not run when the source carries a token")

    assert github_rest.github_token({"GH_TOKEN": "ghp_env"}, never) == "ghp_env"
    assert github_rest.github_token({"GITHUB_TOKEN": "ghp_cfg"}, never) == "ghp_cfg"


def test_github_token_falls_back_to_gh_auth_token():
    calls = []

    def run(cmd, **_k):
        calls.append(cmd)
        return _gh(0, "gho_cli\n")

    assert github_rest.github_token({}, run) == "gho_cli"
    assert calls == [["gh", "auth", "token"]]


def test_github_token_with_no_token_anywhere_is_anonymous():
    """A logged-out gh, a missing binary or a blank value must degrade to anonymous."""
    assert github_rest.github_token({}, lambda *_a, **_k: _gh(1, "")) is None
    assert github_rest.github_token({}, lambda *_a, **_k: _gh(0, "  \n")) is None

    def boom(*_a, **_k):
        raise FileNotFoundError("gh")

    assert github_rest.github_token({"GH_TOKEN": "   "}, boom) is None


def test_github_get_sends_the_token_and_parses_the_body():
    captured = {}

    def opener(req, timeout=None):
        captured["req"], captured["timeout"] = req, timeout
        return io.BytesIO(b'{"check_runs": []}')

    body = github_rest.github_get(
        "repos/o/n/pulls", "tok", user_agent="ua", opener=opener
    )
    assert body == {"check_runs": []}
    req = captured["req"]
    assert req.full_url == "https://api.github.com/repos/o/n/pulls"
    assert req.get_header("Authorization") == "Bearer tok"
    assert req.get_header("User-agent") == "ua"
    assert captured["timeout"] == github_rest.GITHUB_TIMEOUT_S

    github_rest.github_get("repos/o/n/issues", None, user_agent="ua", opener=opener)
    assert captured["req"].get_header("Authorization") is None


@pytest.mark.parametrize("fault", ["open", "read"])
def test_a_cut_off_answer_is_an_oserror_every_caller_handles(fault):
    class CutOff(io.BytesIO):
        def read(self, *_a):
            raise http.client.IncompleteRead(b"{", 10)

    def opener(_req, timeout=None):
        if fault == "open":
            raise http.client.BadStatusLine("")
        return CutOff()

    with pytest.raises(OSError, match="cut-off answer"):
        github_rest.github_get("repos/o/n", None, user_agent="ua", opener=opener)


def test_github_get_counts_an_authenticated_read_under_the_token_it_sends(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("GH_QUOTA_MODE", "record")
    monkeypatch.setenv("GH_QUOTA_DIR", str(tmp_path))
    monkeypatch.setenv("GH_TOKEN", "the-sessions-own-token")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "session-under-test")
    resources = {
        "graphql": {"used": 0, "limit": 5000, "reset": 0},
        "core": {"used": 40, "limit": 5000, "reset": 4_000_000_000},
    }

    def sample(argv, **_kwargs):
        return subprocess.CompletedProcess(
            argv, 0, json.dumps({"resources": resources}), ""
        )

    # Reading the ledger first takes the sample, so the reads below run none of their own.
    ledger = Ledger(root=tmp_path, env={"GH_TOKEN": "builder-token"}, run=sample)
    (window,) = ledger.windows()
    assert window.sessions == {}

    for path, token in [
        ("repos/o/n/commits/abc1234/check-runs?per_page=100", "builder-token"),
        ("repos/o/n/commits/abc1234/check-runs?per_page=100", None),
        ("rate_limit", "builder-token"),
    ]:
        github_rest.github_get(
            path, token, user_agent="ua", opener=lambda *_a, **_k: io.BytesIO(b"{}")
        )

    (window,) = ledger.windows()
    assert window.identity == "tok-" + hashlib.sha256(b"builder-token").hexdigest()[:12]
    assert window.sessions == {
        "session-under-test": {"api rest repos/{o}/{r}/commits/{sha}/check-runs": 1}
    }


def test_every_sandboxed_unit_that_reads_through_github_rest_can_write_the_ledger(
    tmp_path,
):
    reader_units = {
        "builder": "homelab-builder.service",
        "checkout-sync": "homelab-checkout-sync.service",
        "github-checks": "homelab-renovate-dashboard.service",
    }
    importing = {
        Path(dst).parent.name
        for dst, (body, _mode) in _host_packages.package("daniel-box").files.items()
        if dst.endswith(".py") and "github_rest" in imported_modules(body.decode())
    }
    assert importing == reader_units.keys()
    package = render_daniel_box(tmp_path, "failure-alert", *reader_units)
    missing = []
    for unit in reader_units.values():
        lines = (
            package.files[f"/usr/lib/systemd/system/{unit}"][0].decode().splitlines()
        )
        if "ProtectSystem=strict" in lines and (
            "ReadWritePaths=-/var/lib/gh-quota" not in lines
        ):
            missing.append(unit)
    assert missing == []
