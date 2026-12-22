"""`tool_check.py`: the weekly sweep starts only when its sessions are offered no tools.

Run: uv run pytest evals/tests/test_tool_check.py
"""

import json
import os
import sys

import pytest
from lib.proc_testing import write_exec

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tool_check import as_event_stream, main, problem


def _start(tools, servers=()):
    init = {"type": "system", "subtype": "init", "tools": tools}
    return "\n".join(
        [
            '{"type":"system","subtype":"ui_invalidate"}',
            json.dumps({**init, "mcp_servers": list(servers)}),
            '{"type":"result","is_error":true}',
        ]
    )


@pytest.mark.parametrize("tools", [[], ["StructuredOutput"]])
def test_a_session_with_no_reaching_tool_passes(tools):
    assert problem(_start(tools)) is None


@pytest.mark.parametrize(
    ("stdout", "why"),
    [
        (_start(["StructuredOutput", "Read", "Bash"]), "offered tools: Bash, Read"),
        (_start([], [{"name": "x"}]), "1 MCP server"),
        ('{"type":"system","subtype":"init"}', "no tools field"),
        ("Not logged in\n", "no start event"),
        ("", "no start event"),
    ],
)
def test_any_other_start_is_refused(stdout, why):
    assert why in (problem(stdout) or "")


def test_only_the_output_format_changes_in_the_engines_arguments():
    args = ["-p", "--output-format", "json", "--tools", "", "--bare"]
    assert as_event_stream(args) == [
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--tools",
        "",
        "--bare",
    ]


@pytest.mark.parametrize(("judge_tools", "code"), [([], 0), (["Bash"], 1)])
def test_both_sessions_are_started_without_the_key(
    tmp_path, monkeypatch, capsys, judge_tools, code
):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sentinel")
    built = {
        kind: ["--agent", kind, "--output-format", "json"]
        for kind in ("graded", "judge")
    }
    node = str(
        write_exec(tmp_path / "node", f"#!/bin/sh\necho '{json.dumps(built)}'\n")
    )
    claude = write_exec(
        tmp_path / "claude",
        f'#!/bin/sh\necho "$2 ${{ANTHROPIC_API_KEY-none}}" >>{tmp_path}/calls\n'
        f"if [ \"$2\" = judge ]; then echo '{_start(judge_tools)}'; "
        f"else echo '{_start([])}'; fi\n",
    )
    assert main(["--node", node, "--claude", str(claude)]) == code
    assert (tmp_path / "calls").read_text() == "graded none\njudge none\n"
    assert ("the judge session" in capsys.readouterr().out) == bool(code)


def test_an_engine_that_cannot_be_read_refuses_the_sweep(tmp_path, capsys):
    node = str(write_exec(tmp_path / "node", "#!/bin/sh\nexit 1\n"))
    assert main(["--node", node, "--claude", "unused"]) == 1
    assert "could not run" in capsys.readouterr().out
