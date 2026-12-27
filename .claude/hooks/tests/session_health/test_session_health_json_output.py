"""Tests for the SessionStart banner's JSON form: agent context versus operator message.

What the agent acts on goes in `hookSpecificOutput.additionalContext`; the operator's
housekeeping lines go in `systemMessage`, which the model does not see.
"""

import json
from collections.abc import Callable

from _session_health import hook, quiet_probes


def _output(capsys, lines: dict[str, str]) -> dict:
    """main()'s parsed stdout when each named probe reports its line."""

    def says(line: str) -> Callable:
        return lambda *_args: [line]

    probes = {probe: says(line) for probe, line in lines.items()}
    assert hook.main(**quiet_probes(**probes)) == 0
    return json.loads(capsys.readouterr().out)


def test_every_line_the_agent_acts_on_goes_to_additional_context(capsys):
    lines = {
        "target_problems": "  ✗ target loki [loki:3100] down",
        "dirty_primary_problems": "  ✗ primary checkout /srv/checkout is dirty",
        "master_moved_problems": "  ⚠ this branch is 3 commits behind origin/master",
        "other_live_sessions": "  • worktree-other-branch — k8s/roles/x/tasks/main.yml",
        "unlabelled_worktree_lines": "This worktree's name (bridge-abc) was generated.",
    }
    parsed = _output(capsys, lines)
    context = parsed["hookSpecificOutput"]["additionalContext"]
    assert [line for line in lines.values() if line not in context] == []
    assert "systemMessage" not in parsed
    # Claude Code ignores the JSON without the event name.
    assert parsed["hookSpecificOutput"]["hookEventName"] == "SessionStart"


def test_operator_lines_alone_still_reach_the_system_message(capsys):
    lines = {
        "stale_worktree_lines": "  ↳ worktree-merged-branch is ready to remove",
        "remote_fanout_lines": "  ↳ fan-out batch 1345 runs on daniel-server",
    }
    parsed = _output(capsys, lines)
    assert [x for x in lines.values() if x not in parsed["systemMessage"]] == []
    assert "additionalContext" not in parsed["hookSpecificOutput"]
