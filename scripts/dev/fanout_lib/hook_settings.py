"""The hooks a fan-out batch's `claude` runs with through `--settings`.

Claude Code loads project settings from the session's cwd, so a batch in this repo's worktree
gets its hooks from `.claude/settings.json`, and a batch in the dotfiles worktree, which has no
such file, gets none but these. A probe confirmed a `--settings` Stop hook fires under
`claude -p`. Each command names the hook copy under `root` by absolute path, where
`.claude/settings.json` uses `$CLAUDE_PROJECT_DIR`: the hook's cwd follows the agent's `cd`,
and `$CLAUDE_PROJECT_DIR` in another repo's batch names that repo.

`launch.claude_args` passes these from the batch's snapshot of this repo, and the review
pipeline from the copy it holds outside the worktree (`review.held_hooks`).
"""

from dev.fanout_lib.target import Target


def batch_hook_settings(root: str, target: Target) -> dict:
    """The `--settings` hooks a batch in `target` runs from the copy of this repo at `root`.

    Every batch gets `fanout-stop`. Another repo's batch also gets the `block-batch-push` arm
    alone, without the rest of `bash-pretool`, whose arms judge this repo's paths. This repo's
    batch already runs that arm from `.claude/settings.json`, and a second registration would
    only judge each call twice.
    """
    hooks_dir = f"{root}/.claude/hooks"
    stop = {
        "type": "command",
        "command": f"{hooks_dir}/run-hook.sh fanout-stop",
        "timeout": 10,
    }
    hooks: dict = {"Stop": [{"hooks": [stop]}]}
    if not target.is_server:
        push = {
            "type": "command",
            "command": f"{hooks_dir}/run-hook.sh block-batch-push --ask-on-cd",
            "timeout": 15,
        }
        hooks["PreToolUse"] = [{"matcher": "Bash", "hooks": [push]}]
    return {"hooks": hooks}
