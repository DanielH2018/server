"""Load a Claude Code hook by name, and build the Bash call and the batch worktree it judges.

A hook's file name holds hyphens, so a test cannot import it. The hooks directory goes on
`sys.path` here, because a hook imports its siblings by bare name.
"""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

from lib.repo_paths import REPO

HOOKS = REPO / ".claude" / "hooks"
if str(HOOKS) not in sys.path:
    sys.path.insert(0, str(HOOKS))

from _hook_common import BashCall, parse_payload  # noqa: E402  (after the path insert)


def load_hook(name: str) -> ModuleType:
    """A fresh module object for `.claude/hooks/<name>.py`."""
    spec = importlib.util.spec_from_file_location(
        name.replace("-", "_"), HOOKS / f"{name}.py"
    )
    assert spec and spec.loader, "spec_from_file_location found no loader"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def bash_call(command: str, cwd: Path = REPO, **fields: str) -> BashCall:
    """The call a PreToolUse:Bash payload for `command` in `cwd` parses to."""
    call = parse_payload(
        {
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "cwd": str(cwd),
            **fields,
        }
    ).bash()
    assert call is not None, "the payload carries no Bash command"
    return call


def batch_worktree(
    checkout: Path, name: str = "fanout-1", brief: str = "# Fan-out batch\n"
) -> Path:
    """The worktree `name` below `checkout`, with the brief `launch` writes into a batch."""
    root = checkout / ".claude" / "worktrees" / name
    (root / ".fanout").mkdir(parents=True)
    (root / ".fanout" / "brief.md").write_text(brief)
    return root
