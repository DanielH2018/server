"""session-health.py loaded as a module, and a full set of quiet probes for its main()."""

from collections.abc import Callable

from _hook_testing import HOOKS, load_hook, parse_payload

HOOK = HOOKS / "session-health.py"
hook = load_hook("session-health")


def quiet_probes(payload: dict | None = None, **overrides: Callable) -> dict:
    """main()'s keyword seams: `payload` on stdin, and probes that report nothing.

    Each real probe reads live state, such as this checkout's git or the machine's worktrees,
    and the monkeypatch ratchet (tests/_ratchet.py) allows no patch of a first-party module.
    """
    event = parse_payload(payload or {"source": "startup"})
    return {
        "read_payload": lambda: event,
        "target_problems": lambda: [],
        "master_moved_problems": lambda: [],
        "dirty_primary_problems": lambda: [],
        "other_live_sessions": lambda cwd: [],
        "unlabelled_worktree_lines": lambda cwd: [],
        "stale_worktree_lines": lambda repo: [],
        "remote_fanout_lines": lambda: [],
        **overrides,
    }
