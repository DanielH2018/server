from dev.fanout_lib.target import Target


def batch_hook_settings(root: str, target: Target) -> dict:
    """The `--settings` hooks a batch in `target` runs from the copy of this repo at `root`.

    Another repo's batch gets the `block-batch-push` arm alone, without the rest of
    `bash-pretool`, whose arms judge this repo's paths. This repo's batch gets none: it already
    runs that arm from `.claude/settings.json`, and a second registration would only judge each
    call twice.
    """
    if target.is_server:
        return {"hooks": {}}
    push = {
        "type": "command",
        "command": f"{root}/.claude/hooks/run-hook.sh block-batch-push --ask-on-cd",
        "timeout": 15,
    }
    return {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [push]}]}}
