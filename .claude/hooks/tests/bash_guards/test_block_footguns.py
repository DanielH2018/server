#!/usr/bin/env python3
"""Tests for the footgun PreToolUse guard.

Each rule is an accept/reject pair: the command it must refuse, and the near-miss it must let
through. A guard that fires on everything and one that fires on nothing are indistinguishable
from the passing side alone.

Run: uv run pytest .claude/hooks
"""

import importlib.util
import os
import sys

import pytest

_HOOK = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "block-footguns.py",
)
_REPO = os.path.dirname(os.path.dirname(os.path.dirname(_HOOK)))
sys.path.insert(0, os.path.dirname(_HOOK))
_spec = importlib.util.spec_from_file_location("block_footguns", _HOOK)
assert _spec and _spec.loader, "spec_from_file_location found no loader"
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

from _hook_common import Unsplittable  # noqa: E402  (after the path insert)


def test_a_remote_non_git_command_is_clean():
    assert _mod.problem("ssh daniel-pi 'docker ps'") is None


def test_an_unreadable_command_naming_a_rule_binary_asks():
    """The package's contract: a non-ok parse is a refusal, never "nothing here"."""
    decision, reason = _mod.decide("kubectl rollout restart 'oops")
    assert decision == "ask"
    assert "unbalanced-quote" in reason


def test_an_unreadable_command_naming_no_rule_binary_is_left_alone():
    """The near miss: text that could not reach a rule however it was split costs no prompt."""
    assert _mod.decide("echo 'oops") == (None, None)


def test_every_rule_binary_reaches_a_rule():
    """The gate is a hand-written list beside `_RULES`; this is what keeps a rule added with a
    new binary from being an `ask` the gate never opens. Each name here must be the command
    word of something `problem` denies."""
    denied_by = {
        "kubectl": "kubectl rollout restart deploy/x",
        "ssh": "ssh daniel-pi 'git status'",
        "gh": "gh issue create --title x",
        "ab": "ab -n 100 https://sonarr.daniel-hunter.com/",
        "flux": "flux tag artifact oci://ghcr.io/o/a:sha-1 --tag prod",
        "crane": "crane tag ghcr.io/o/a:sha-1 prod",
        "oras": "oras tag ghcr.io/o/a:sha-1 prod",
    }
    assert set(denied_by) <= _mod._RULE_BINARIES
    for name, command in denied_by.items():
        assert _mod.problem(command), f"{name!r} is in the gate but denies nothing"


def _missing_segmenter(command):
    """The half-deployed host's splitter: hook code present, `claude_guard` not yet applied."""
    raise Unsplittable("segmenter-missing", "not deployed")


def test_a_missing_segmenter_asks_for_a_rule_shaped_command():
    """A silent fail-open here would retire every rule on exactly the host `_claude_guard`'s
    DECIDED marker was written about, so it is an `ask` that names the fix."""
    decision, reason = _mod.decide(
        "kubectl rollout restart deploy/x", split=_missing_segmenter
    )
    assert decision == "ask"
    assert "chezmoi apply" in reason


def test_a_local_segment_in_the_path_does_not_exempt_a_public_host():
    """The bypass in this rule's first draft.

    It tested `".local." not in word` against the WHOLE argument, so a `.local.` anywhere in the
    path read as a LAN target and the burst went through to the public name. Matching on the
    parsed hostname by suffix is what closes it.
    """
    assert (
        _mod.problem("ab -n 120 https://n8n.daniel-hunter.com/x/.local./y") is not None
    )


def test_a_bare_host_argument_is_matched():
    """Not every load generator takes a URL; `siege n8n.daniel-hunter.com` is the bare form."""
    assert _mod.problem("siege -c 20 n8n.daniel-hunter.com") is not None


def test_a_plain_curl_to_the_public_name_is_clean():
    """One request is ordinary. Only a tool built to make many is the signature."""
    assert _mod.problem("curl -sS https://n8n.daniel-hunter.com/healthz") is None


@pytest.mark.parametrize(
    "command",
    [
        "pyright scripts/lib/git.py",
        "uv run --frozen pyright scripts/lib/git.py",
        "uv run --group lint python -m pyright scripts/lib/git.py",
        ".venv/bin/pyright scripts/lib/git.py",
    ],
)
def test_a_typed_pyright_is_sent_to_the_test_slots(command):
    found = _mod.problem(command)
    assert found and found.endswith("run_slot.py -- pyright scripts/lib/git.py")


@pytest.mark.parametrize(
    "command",
    [
        "uv run python scripts/dev/run_slot.py -- pyright scripts/lib/git.py",
        "uv run pyright --version",
        "uv run pytest -k pyright tests/repo",
        "grep -rn pyright docs",
    ],
)
def test_a_slotted_pyright_or_a_mention_of_it_is_clean(command):
    assert _mod.problem(command) is None


def test_leading_keywords_are_stripped_but_later_ones_are_not():
    from _hook_common import strip_shell_keywords

    stage = ["until", "!", "pgrep", "-f", "x;", "do", "sleep", "15;", "done"]
    assert strip_shell_keywords(stage) == [
        "pgrep",
        "-f",
        "x;",
        "do",
        "sleep",
        "15;",
        "done",
    ]


def test_stripping_a_stage_that_is_all_keywords_is_empty_not_an_error():
    from _hook_common import strip_shell_keywords

    assert strip_shell_keywords(["until", "!"]) == []


def test_a_gh_issue_create_aimed_at_another_repo_names_findings_open_repo():
    """The wrapper files into another repo too, so the reason names that door."""
    for command in (
        "gh issue create -R DanielH2018/dotfiles --title x",
        "gh issue create --repo DanielH2018/dotfiles --title x",
        "gh issue create --repo=DanielH2018/dotfiles --title x",
        "gh issue create -RDanielH2018/dotfiles --title x",
    ):
        assert "findings.py open --repo DanielH2018/dotfiles" in _mod.problem(command)


@pytest.mark.parametrize(
    "command",
    [
        "gh workflow run ci.yml",
        "gh workflow run CI",
        "gh workflow run ci.yaml",
        "gh workflow run ci.yml --ref master",
        "gh workflow run ci.yml --ref=master",
        "gh workflow run ci.yml -r master",
        "gh workflow run ci.yml -r=refs/heads/master",
        "gh --repo DanielH2018/server workflow run ci.yml",
        "gh workflow run ci.yml --ref",
    ],
)
def test_a_ci_dispatch_aimed_at_master_is_denied(command):
    """FLAGGED half, one entry per form gh accepts — including the flag with no value, which
    resolves to the default branch exactly as the bare form does."""
    assert "pins the SHA to fail" in (_mod.problem(command) or "")


@pytest.mark.parametrize(
    "command",
    [
        "gh workflow run ci.yml --ref worktree-fanout-2402",
        "gh workflow run ci.yml --ref=my-branch",
        "gh workflow run ci.yml -r my-branch",
        "gh workflow run docs-refresh.yml",
        "gh workflow list",
        "gh run list --workflow ci.yml",
        "gh run view --log-failed",
        "grep -rn 'gh workflow run ci.yml' docs",
    ],
)
def test_a_branch_dispatch_and_the_near_misses_stay_clean(command):
    """CLEAN half: dispatching a branch is the sanctioned form, a branch SHA is not one
    checkout-sync walks, and nothing that merely NAMES the command may be denied."""
    assert _mod.problem(command) is None
