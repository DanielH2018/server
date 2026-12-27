#!/usr/bin/env python3
"""claude-memory-sync copies daniel-box's Claude memory store to daniel-server, one way.

daniel-box is the source, and the copy overwrites. Three things decide whether it does that
rather than something quieter or worse:

1. Direction and `--delete`. Reversed, the copy overwrites the store sessions write; without
   `--delete`, the far store keeps every entry daniel-box archived, which is the defect.
2. The empty-source guard. `--delete` from an empty or missing directory wipes the far store.
3. The write bits. Without `--chmod=a-w` a session on the far host can write a memory, and
   the next run deletes it without a message.

Run: uv run pytest hosts/tests/claude_code/test_claude_memory_sync.py
"""

import re

from _setup_render import render_component_text

SERVICE = "claude-memory-sync.service.j2"


def _render(**overrides: object) -> str:
    """The sync unit rendered at inventory values, `overrides` on top.

    Through `_setup_render` rather than a context this module assembles: the defaults here are
    themselves Jinja (`claude_code_memory_sync_dir` derives from the checkout path), and the
    harness resolves them the way Ansible does (#3202).
    """
    return render_component_text("claude-code", SERVICE, overrides)


def _exec_start(rendered: str) -> str:
    folded = re.sub(r"\\\n\s*", " ", rendered)
    lines = [ln for ln in folded.splitlines() if ln.startswith("ExecStart=")]
    assert len(lines) == 1, f"expected one ExecStart, got {lines}"
    return " ".join(lines[0].split())


def test_copy_runs_from_this_host_to_the_target_with_delete():
    store = "/home/ubuntu/.claude/projects/-home-ubuntu-server/memory"
    cmd = _exec_start(_render())
    assert cmd.endswith(f" {store}/ daniel-server:{store}/"), (
        f"the copy must push the local store to the target, trailing slashes on both; got {cmd}"
    )
    assert "--delete" in cmd, (
        "without --delete the far store keeps every entry this host archived"
    )
    assert "BatchMode=yes" in cmd, "a missing key must fail the unit, not prompt"
    assert " --chmod=a-w " in cmd, (
        "a session on the target could write a memory, which the next run deletes in silence"
    )


OPERATOR_STORE = "/home/ubuntu/.claude/projects/-home-ubuntu-server/memory"
AGENT_STORE = "/var/lib/claude/.claude/projects/-var-lib-claude-server/memory"


def test_the_source_follows_the_user_and_the_target_stays_the_operators_store():
    """Sessions on the target run as the operator, so the agent's path means nothing there."""
    rendered = _render(claude_code_user="claude")
    cmd = _exec_start(rendered)
    assert cmd.endswith(f" {AGENT_STORE}/ daniel-server:{OPERATOR_STORE}/"), (
        f"the source must be the agent's store and the target the operator's; got {cmd}"
    )
    assert f"ExecCondition=/usr/bin/test -s {AGENT_STORE}/MEMORY.md" in rendered, (
        "the empty-source guard must read the store the copy reads"
    )


def test_an_empty_source_never_reaches_delete():
    rendered = _render()
    store = "/home/ubuntu/.claude/projects/-home-ubuntu-server/memory"
    assert f"ExecCondition=/usr/bin/test -s {store}/MEMORY.md" in rendered, (
        "--delete from an empty or missing store would wipe the far one; the unit must "
        "skip unless the index exists and is non-empty"
    )
    assert "OnFailure=homelab-retry@%n.service" in rendered
