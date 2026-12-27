"""A crashed run must report itself, rather than leave the NotReporting rule to expire.

The unit's textfile write is its `ExecStartPost`, which systemd runs only when the process
exited 0. A crash writes nothing, so `CheckNotReporting` would fire hours later with no
reason attached, and look like a host that is simply off. The reason reaches the runs file and
Discord.

Boundaries come through `renovate_agent.AgentTools` and the config path is a parameter, so
nothing here patches a module attribute.

Run: uv run pytest hosts/components/renovate-agent/tests/test_crash_report.py
"""

import pathlib

import renovate_agent


def _config(tmp_path: pathlib.Path) -> str:
    cfg = tmp_path / "config.env"
    lines = ["DISCORD_WEBHOOK=https://discord.example/hook", f"STATE_DIR={tmp_path}"]
    cfg.write_text("\n".join(lines) + "\n")
    return str(cfg)


def test_a_crash_posts_the_exception_text_to_discord_and_the_runs_file(tmp_path):
    posts, spools = [], []

    def post(webhook, body, user_agent, log=None, spool_dir=None):
        posts.append(body)
        spools.append(spool_dir)
        return True

    renovate_agent.report_crash(
        RuntimeError("git worktree add failed: already exists"),
        renovate_agent.AgentTools(discord_post=post),
        _config(tmp_path),
    )

    assert posts and "CRASHED" in posts[0] and "already exists" in posts[0]
    # A crash inside an outage is the post the spool exists for.
    assert spools == [str(tmp_path / "discord-spool")]
    (line,) = (tmp_path / renovate_agent.RUNS_FILE).read_text().splitlines()
    assert '"result": "crashed"' in line and "already exists" in line
