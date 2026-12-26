#!/usr/bin/env python3
"""Tests for the block-protected-bash PreToolUse guard.

Every rule is a `..._is_flagged` / `..._is_clean` pair. A guard that fires on everything and
one that fires on nothing are indistinguishable from the passing side alone, so each arm here
carries the input it must act on AND the near miss it must leave alone.

The flagged write cases are an in-place `sed`, a heredoc redirect and a `tee`.

Run: uv run pytest .claude/hooks/tests/bash_guards/test_block_protected_bash.py
"""

import importlib.util
import io
import json
import os
import sys

import pytest
from hypothesis import given
from hypothesis import strategies as st

_HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_REPO = os.path.dirname(os.path.dirname(_HERE))
sys.path.insert(0, _HERE)  # block-protected-bash.py imports _hook_common


def _load(name):
    spec = importlib.util.spec_from_file_location(
        name.replace("-", "_"), os.path.join(_HERE, f"{name}.py")
    )
    assert spec and spec.loader, "spec_from_file_location found no loader"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_mod = _load("block-protected-bash")

# Arm 1: writes to a protected file

# Paths that exist in this repo and that classify() rejects. A secret's file is detected by
# CONTENT (its SOPS integrity MAC), docs/reference/ by the generated_from: banner.
FLAGGED_WRITES = [
    "sed -i s/a/b/ secrets/values/sonarr_api_key.sops.env",
    "cat > docs/assets/generated/critical-memory-p95.json <<EOF",
    "tee docs/reference/services.md",
    "echo x >> secrets/values/sonarr_api_key.sops.env",
    "perl -pi -e s/a/b/ secrets/values/sonarr_api_key.sops.env",
]

# Near misses, each one token from a case above: host_vars and group_vars are plaintext.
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


def _run_main(monkeypatch, capsys, payload):
    monkeypatch.setattr(_mod.sys, "stdin", io.StringIO(json.dumps(payload)))
    assert _mod.main() == 0
    out = capsys.readouterr().out.strip()
    return json.loads(out)["hookSpecificOutput"] if out else None


def test_a_payload_with_cwd_does_not_read_the_process_cwd(
    monkeypatch, capsys, tmp_path
):
    """The near miss: a `cwd` in the payload wins, and the same relative path names nothing
    protected there, so the process cwd being the repo must not leak into the verdict."""
    monkeypatch.chdir(_REPO)
    out = _run_main(
        monkeypatch,
        capsys,
        {
            "tool_name": "Bash",
            "tool_input": {"command": FLAGGED_WRITES[0]},
            "cwd": str(tmp_path),
        },
    )
    assert out is None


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
