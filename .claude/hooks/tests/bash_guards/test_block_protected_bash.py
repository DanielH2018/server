#!/usr/bin/env python3
"""Tests for the block-protected-bash PreToolUse guard.

Two properties hold every write shape, once around a protected file and once around an ordinary
one. The examples are the cases they do not reach.

Run: uv run pytest .claude/hooks/tests/bash_guards/test_block_protected_bash.py
"""

import pytest
from _hook_testing import bash_call, load_hook
from hypothesis import given
from hypothesis import strategies as st
from lib.repo_paths import REPO

_REPO = str(REPO)
_mod = load_hook("block-protected-bash")

CLEAN_WRITES = [
    "echo x > /tmp/scratch.txt",
    "sed -i s/a/b/ README.md",
    "cat secrets/values/sonarr_api_key.sops.env",
    "echo x >> hosts/daniel-box/vars.yml",
    "echo x >> docs/index.md",
    "grep -n 'sed -i secrets/values/sonarr_api_key.sops.env' notes.md",
]


@pytest.mark.parametrize("command", CLEAN_WRITES)
def test_an_ordinary_bash_write_is_clean(command):
    decision, _ = _mod.decide(command, _REPO)
    assert decision is None, f"should not act on: {command}"


def test_a_write_into_another_checkouts_generated_tree_is_flagged(tmp_path):
    """The checkout that owns the target decides, not the cwd, as in the Edit hook.

    The generated-docs trees are anchored at the root `classify` is given. A worktree session
    writing by absolute path into the primary checkout, or the reverse, was checked against the
    cwd's trees, which the target is not in, and passed silently.
    """
    (tmp_path / ".git").mkdir()
    decision, reason = _mod.decide(
        f"tee {_REPO}/docs/reference/services.md", str(tmp_path)
    )
    assert decision == "ask"
    assert "docs/reference/services.md" in reason


def test_a_payload_with_cwd_does_not_read_the_process_cwd(monkeypatch, tmp_path):
    """The same relative path names nothing protected below the payload's `cwd`."""
    monkeypatch.chdir(REPO)
    call = bash_call("sed -i s/a/b/ secrets/values/sonarr_api_key.sops.env", tmp_path)
    assert _mod.decision(call) is None


_WRITERS = (
    "sed -i s/a/b/ {}",
    "perl -pi -e s/a/b/ {}",
    "echo x > {}",
    "echo x >> {}",
    "tee {}",
    "tee -a {}",
)
_HARMLESS = ("ls", "git status", "true", "echo done")
_CONNECTORS = (" && ", " || ", "; ", " | ", "\n", "&&", ";")


@st.composite
def _reshaped(draw, targets):
    """A write to one of `targets`, its target maybe quoted, between harmless stages."""
    quote = draw(st.sampled_from(("", "'", '"')))
    target = draw(st.sampled_from(targets))
    write = draw(st.sampled_from(_WRITERS)).format(f"{quote}{target}{quote}")
    stage, connector = st.sampled_from(_HARMLESS), st.sampled_from(_CONNECTORS)
    before = draw(st.lists(st.tuples(stage, connector), max_size=2))
    after = draw(st.lists(st.tuples(connector, stage), max_size=2))
    return "".join(s + c for s, c in before) + write + "".join(c + s for c, s in after)


@given(
    _reshaped(("secrets/values/sonarr_api_key.sops.env", "docs/reference/services.md"))
)
def test_a_protected_write_is_flagged_quoted_or_between_other_commands(command):
    assert _mod.decide(command, _REPO)[0] == "ask", command


@given(_reshaped(("README.md", "/tmp/scratch.txt")))
def test_the_same_shapes_around_an_ordinary_file_are_clean(command):
    assert _mod.decide(command, _REPO)[0] is None, command
