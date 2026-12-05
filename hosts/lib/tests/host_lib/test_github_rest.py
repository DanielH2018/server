import hashlib
import json
import subprocess
from pathlib import Path

import github_rest
import pytest
from _checkout_package import render_daniel_box
from gh_quota import Ledger

from lib import yaml_fast
from lib.json_types import as_object, as_object_list
from lib.repo_paths import REPO


GH_QUOTA_FILE = Path(__file__).parents[3] / "components/gh-quota/files/gh_quota.py"


@pytest.fixture(autouse=True)
def _checkout_gh_quota(monkeypatch):
    """Load the checkout's ledger module, never the copy installed at /usr/lib/homelab."""
    monkeypatch.setenv("GH_QUOTA_MODULE", str(GH_QUOTA_FILE))


class _Body:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self) -> bytes:
        return b'{"ok":true}'


# The anonymous limit is 60/hour per source IP, shared by every caller, so each rule is an
# accept/reject pair.


class _GhProc:
    def __init__(self, returncode, stdout):
        self.returncode = returncode
        self.stdout = stdout


def test_github_token_from_the_source_wins_without_running_gh():
    def never(*_a, **_k):
        raise AssertionError("gh must not run when the source carries a token")

    assert github_rest.github_token({"GH_TOKEN": "ghp_env"}, never) == "ghp_env"
    assert github_rest.github_token({"GITHUB_TOKEN": "ghp_cfg"}, never) == "ghp_cfg"


def test_github_token_falls_back_to_gh_auth_token():
    calls = []

    def run(cmd, **_k):
        calls.append(cmd)
        return _GhProc(0, "gho_cli\n")

    assert github_rest.github_token({}, run) == "gho_cli"
    assert calls == [["gh", "auth", "token"]]


def test_github_token_with_no_token_anywhere_is_anonymous():
    """A logged-out gh, a missing binary or a blank value must degrade to anonymous."""
    assert github_rest.github_token({}, lambda *_a, **_k: _GhProc(1, "")) is None
    assert github_rest.github_token({}, lambda *_a, **_k: _GhProc(0, "  \n")) is None

    def boom(*_a, **_k):
        raise FileNotFoundError("gh")

    assert github_rest.github_token({"GH_TOKEN": "   "}, boom) is None


def test_github_get_sends_the_token_and_parses_the_body():
    captured = {}

    class _Json(_Body):
        def read(self, *_a):
            return b'{"check_runs": []}'

    def opener(req, timeout=None):
        captured["req"], captured["timeout"] = req, timeout
        return _Json()

    body = github_rest.github_get(
        "repos/o/n/pulls", "tok", user_agent="ua", opener=opener
    )
    assert body == {"check_runs": []}
    req = captured["req"]
    assert req.full_url == "https://api.github.com/repos/o/n/pulls"
    assert req.get_header("Authorization") == "Bearer tok"
    assert req.get_header("User-agent") == "ua"
    assert captured["timeout"] == github_rest.GITHUB_TIMEOUT_S


def test_as_object_refuses_a_body_that_is_not_an_object():
    with pytest.raises(ValueError, match="pulls: expected a JSON object, got list"):
        github_rest.as_object([], "pulls")


def test_as_object_list_names_the_entry_that_is_not_an_object():
    assert github_rest.as_object_list([{"n": 1}], "pulls") == [{"n": 1}]
    with pytest.raises(
        ValueError, match=r"pulls\[1\]: expected a JSON object, got str"
    ):
        github_rest.as_object_list([{"n": 1}, "x"], "pulls")


def test_as_int_refuses_a_bool():
    assert github_rest.as_int(7, "number") == 7
    with pytest.raises(ValueError, match="number: expected an integer, got bool"):
        github_rest.as_int(True, "number")


def test_github_get_without_a_token_sends_no_authorization_header():
    captured = {}

    class _Json(_Body):
        def read(self, *_a):
            return b"[]"

    def opener(req, timeout=None):
        captured["req"] = req
        return _Json()

    github_rest.github_get("repos/o/n/issues", None, user_agent="ua", opener=opener)
    assert captured["req"].get_header("Authorization") is None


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

    class _Json(_Body):
        def read(self, *_a):
            return b"{}"

    for path, token in [
        ("repos/o/n/commits/abc1234/check-runs?per_page=100", "builder-token"),
        ("repos/o/n/commits/abc1234/check-runs?per_page=100", None),
        ("rate_limit", "builder-token"),
    ]:
        github_rest.github_get(
            path, token, user_agent="ua", opener=lambda *_a, **_k: _Json()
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
        "renovate-notify": "homelab-renovate-notify.service",
    }
    shipping = {
        spec.parent.name
        for spec in (REPO / "hosts" / "components").glob("*/component.yml")
        if any(
            f.get("lib") == "github_rest.py"
            for f in as_object_list(
                as_object(yaml_fast.safe_load(spec.read_text()), "component.yml").get(
                    "files"
                ),
                "files",
            )
        )
    }
    assert shipping == reader_units.keys()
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
