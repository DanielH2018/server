"""Tests for the uv-python PreToolUse rewrite arm.

The arm exists because this repo requires Python 3.15 and the hosts' /usr/bin/python3 is 3.14
with none of the venv's packages. A bare `pytest` therefore fails with an error that names a
repo file, which reads as a repo bug. The rewrite makes the documented `uv run` rule
structural.

Every failure of this arm is silent by construction: its posture is "no rewrite -> the
command stands", so a broken rewrite does not error, it just stops rewriting — which is
indistinguishable from a command that was never meant to be rewritten. Hence a corpus
rather than a smoke test.

Two properties matter more than any single vector:

* **Idempotence.** `uv run pytest` must not become `uv run uv run pytest`. The arm gets
  this from its pattern (a wrapped segment's first word is `uv`), not from a check, so a
  pattern edit can lose it without any other test noticing.
* **Quoted text is never spliced.** `;`/`&&`/`|` separate commands outside quotes and
  separate nothing inside them, so the arm tracks quote state rather than pattern-matching
  the characters. Losing that turns `python3 -c 'a; python3 b'` into a corrupted program —
  while a guard crude enough to bail on any quote at all would miss
  `cd "$HOME/server" && pytest`, the most common multi-segment invocation in a worktree.
  Both directions are covered below.

This is the fifth arm of `bash-pretool.py`, so the corpus calls `rewrite_command` directly and
`test_the_dispatcher_emits_the_rewrite` covers the one thing that only the dispatcher can get
wrong.

Run: uv run pytest .claude/hooks/tests/bash_guards/test_uv_python.py
"""

import importlib.util
import os
import sys

import pytest
from _hook_common import parse_payload

HOOKS = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_REPO = os.path.dirname(os.path.dirname(HOOKS))
sys.path.insert(0, HOOKS)  # the sibling arms import _hook_common


def _load(name):
    spec = importlib.util.spec_from_file_location(
        name.replace("-", "_"), os.path.join(HOOKS, f"{name}.py")
    )
    assert spec and spec.loader, "spec_from_file_location found no loader"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


arm = _load("uv-python")


def rewrite(command, tool_name="Bash", mode="default"):
    """The arm's rewritten command for a PreToolUse payload, or None."""
    call = parse_payload(
        {
            "tool_name": tool_name,
            "tool_input": {"command": command},
            "permission_mode": mode,
        }
    ).bash()
    return arm.rewrite(call) if call else None


# The fail-open posture
#
# A refusal is a None return, and None means the command stands.


@pytest.mark.parametrize(
    "command,expected",
    [
        ("pytest", "uv run pytest"),
        ("pytest tests", "uv run pytest tests"),
        ("py.test", "uv run py.test"),
        ("python -V", "uv run python -V"),
        ("python3 -m pytest", "uv run python3 -m pytest"),
        # A shebang-invoked script names no interpreter, so nothing python-shaped
        # appears in the command at all — it would otherwise reach 3.12 unnoticed.
        (
            "./scripts/diagnostics/probe.py targets",
            "uv run ./scripts/diagnostics/probe.py targets",
        ),
        (
            "scripts/deploy_tools/deploy_tags.py --list",
            "uv run scripts/deploy_tools/deploy_tags.py --list",
        ),
    ],
)
def test_bare_invocations_are_routed_through_uv(command, expected):
    assert rewrite(command) == expected


# A `VAR=x.py` word is a shell assignment, not a script invocation. The arm once rewrote it
# to `uv run P=…`, which failed with `Failed to spawn: P=…`. The pair proves the fix
# skips only the assignment rather than abandoning the whole command.


def test_a_py_valued_assignment_is_left_alone():
    assert rewrite('P=path/to/x.py; sed -n 1p "$P"') is None


@pytest.mark.parametrize(
    "command",
    [
        # No ansible CLI is installed for the arm to route.
        "ansible-playbook ansible/deploy.yml --check",
        # Idempotence: the property the pattern must never lose.
        "uv run pytest",
        "uv run python scripts/diagnostics/probe.py targets",
        "uv run --no-sync python foo.py",
        # Not a segment start — these are arguments, not programs.
        "which python3",
        "command -v pytest",
        "cat scripts/diagnostics/probe.py",
        "grep -n pytest prek.toml",
        # Nothing python-shaped at all.
        "ls -la",
        "git status",
    ],
)
def test_unaffected_commands_are_left_untouched(command):
    assert rewrite(command) is None


# Quoting: the splice this arm must not perform


def test_quoted_program_text_is_never_spliced():
    """The `;` here is inside the -c program, not a command separator.

    Rewriting at it would insert `uv run` into the Python source and change what the command means.
    """
    out = rewrite("""python3 -c 'a = 1; python3 = 2'""")
    assert out == """uv run python3 -c 'a = 1; python3 = 2'"""


def test_a_quoted_cd_prefix_still_reaches_the_test_command():
    """The shape a worktree session actually types.

    A guard that bailed on the mere presence of a quote would leave this `pytest` bare — the exact
    failure the arm exists to prevent, and silently.
    """
    assert (
        rewrite('cd "$HOME/server" && pytest') == 'cd "$HOME/server" && uv run pytest'
    )


def test_a_command_substitution_separator_is_a_real_separator():
    """`;` inside `$(...)` genuinely separates commands, so rewriting there is correct."""
    assert rewrite("echo $(cd x; pytest)") == "echo $(cd x; uv run pytest)"


def test_an_unterminated_quote_leaves_the_command_alone():
    assert rewrite("""python3 -c 'unterminated && pytest""") is None


# Heredocs: a document body is data, not a command sequence, even when a body line starts
# with a `.py` filename. The vectors are apostrophe-free: an apostrophe flips the quote state,
# and the unterminated-quote bail would return None for the wrong reason.


def test_a_commit_message_naming_a_py_file_is_left_alone():
    """The reported symptom: `git commit -F -` with a message body naming a script."""
    assert (
        rewrite("git commit -F - <<'EOF'\nSubject line\n\nprobe.py runs the gate.\nEOF")
        is None
    )


@pytest.mark.parametrize(
    "command",
    [
        # An unquoted delimiter is still a delimiter.
        "cat <<EOF > /tmp/note\nprobe.py runs the gate.\nEOF",
        # A double-quoted one likewise.
        'cat <<"EOF" > /tmp/note\npytest -q covers it.\nEOF',
        # `<<-` strips leading tabs from the terminator, so the body ends at the tabbed EOF.
        "cat <<-EOF > /tmp/note\npython3 is named here.\n\tEOF",
        # A heredoc writing a Python file: the body is source, never a command.
        "cat > scripts/foo.py <<'EOF'\nimport os\n\npython3 is discussed, not invoked\nEOF",
        # The body ends the command text with no trailing newline.
        "cat <<'EOF'\nansible-playbook deploy.yml is the command\nEOF",
    ],
)
def test_heredoc_bodies_are_never_rewritten(command):
    assert rewrite(command) is None


def test_a_command_after_a_heredoc_is_still_rewritten():
    """The proof the fix skips the body rather than abandoning the whole command.

    Without this, a fix that simply bailed on any heredoc would pass every test above while
    leaving the `pytest` after it bare — the silent failure this arm exists to prevent.
    """
    command = "cat <<'EOF' > /tmp/note\nprobe.py runs the gate.\nEOF\npytest -q"
    assert (
        rewrite(command)
        == "cat <<'EOF' > /tmp/note\nprobe.py runs the gate.\nEOF\nuv run pytest -q"
    )


def test_an_unterminated_heredoc_leaves_the_command_alone():
    """Same posture as an unterminated quote: the body's extent is a guess, so do not splice."""
    assert rewrite("cat <<'EOF'\nprobe.py runs the gate.\n") is None


def test_two_heredocs_opened_on_one_line_leave_the_command_alone():
    """Rare enough that bailing beats queueing: the second body's extent is unread."""
    assert rewrite("cat <<A <<B\npytest\nA\npytest\nB") is None


def test_a_here_string_is_not_a_heredoc():
    """`<<<` is a single-line redirection with no body to skip."""
    assert rewrite("pytest <<< 'python3 data'") == "uv run pytest <<< 'python3 data'"


# Auto mode, where a rewrite costs a refusal: a program the host interpreter can run stays.

_STDLIB_ONLY = [
    "python3 -c 'import json, sys; print(json.load(sys.stdin))'",
    "cat data.json | python3 -c 'import json, os.path; print(os.path.sep)'",
    "cd /tmp && python3 -I -c \"import re; print('a\\n')\" | head -1",
    "python3 -Ic 'from collections import Counter'",
    "python3 - <<'EOF'\nimport tomllib\nprint(tomllib)\nEOF",
    "python3 <<EOF\nimport csv\nEOF",
    "python3 -c 'import os'; python3 - <<'EOF' > out.txt\nimport re\nEOF",
]


@pytest.mark.parametrize("command", _STDLIB_ONLY)
def test_auto_mode_leaves_a_standard_library_program_alone(command):
    assert rewrite(command, mode="auto") is None


@pytest.mark.parametrize("command", _STDLIB_ONLY)
def test_outside_auto_mode_a_standard_library_program_is_still_rewritten(command):
    assert "uv run python3" in rewrite(command)


@pytest.mark.parametrize(
    "command",
    [
        "pytest",
        "python3 -V",
        "python3 -m json.tool x.json",
        "python3 scripts/diagnostics/probe.py targets",
        "python -c 'import json'",
        "python3 -c 'import yaml'",
        "python3 -c 'from . import x'",
        "python3 -c 'import sys; sys.path.insert(0, \"scripts\")'",
        "python3 -c 'import importlib'",
        "python3 -c 'print('",
        'python3 -c "print($HOME)"',
        'python3 -c "$PROGRAM"',
        "cat x.py | python3 -",
        "python3 - < x.py",
        "python3 <<< 'import os'",
        "python3 - <<EOF\nprint($X)\nEOF",
        "python3 - <<'EOF'\nimport yaml\nEOF",
        "python3 -c 'import os' && pytest",
        "python3 -c 'import os'; echo $(cd x; python3 foo.py)",
    ],
)
def test_auto_mode_still_routes_what_the_host_cannot_be_shown_to_run(command):
    assert rewrite(command, mode="auto") is not None


# Through the dispatcher
#
# Everything above drives the arm directly. These two cover the half only the dispatcher can
# get wrong: that the rewrite reaches the emitted `hookSpecificOutput` at all, and that it
# rides beside another arm's verdict rather than replacing it.
