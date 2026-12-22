"""Check that the weekly eval sweep's Claude sessions are offered no tools.

The sweep runs as the operator's user, and the empty tool list is what contains a graded
session, so the sweep runs this check before its first paid call. The flags come from the
chezmoi engine's own builders, for the graded session and for the judge, and `claude` starts
with them and with no API key. It reports the session's tools and MCP servers and then stops
at the missing sign-in, so the check costs nothing.

Exits 0 when neither session is offered anything beyond the judge's StructuredOutput, which
only returns its verdict. Exits 1 on any other tool, on any MCP server, and on a start whose
tool list it cannot read.

Usage: uv run python evals/tool_check.py [--engine-lib DIR] [--node PATH] [--claude PATH]
"""

import argparse
import json
import os
import subprocess
from pathlib import Path

ENGINE_LIB = Path.home() / ".local" / "share" / "chezmoi" / "evals" / "lib"
ALLOWED = frozenset({"StructuredOutput"})
TIMEOUT_S = 60
KEY = "ANTHROPIC_API_KEY"

# `agentsFile` takes the agents JSON itself, because `claude --agents` accepts either form.
_ARGS_JS = """
const [lib] = process.argv.slice(-1);
const { buildHermeticAgentArgs } = await import(`${lib}/claude-cli.mjs`);
const { buildJudgeArgs, JUDGE_AGENTS } = await import(`${lib}/judge.mjs`);
const agents = JSON.stringify({ graded: { description: 'tool check', prompt: 'Say ok.' } });
console.log(JSON.stringify({
  graded: buildHermeticAgentArgs({ agentsFile: agents, name: 'graded', maxBudgetUsd: 0.01 }),
  judge: buildJudgeArgs({ agentsFile: JUDGE_AGENTS, maxBudgetUsd: 0.01 }),
}));
"""


def engine_args(node: str, engine_lib: Path) -> dict[str, list[str]]:
    """The `claude` arguments the engine builds for each kind of session.

    The engine adds `--bare` only when a key is set, as it is in a sweep, so `node` gets a
    placeholder.
    """
    out = subprocess.run(
        [node, "--input-type=module", "-e", _ARGS_JS, str(engine_lib)],
        env={**os.environ, KEY: "placeholder"},
        capture_output=True,
        text=True,
        timeout=TIMEOUT_S,
        check=True,
    )
    return json.loads(out.stdout)


def as_event_stream(args: list[str]) -> list[str]:
    """`args` with the output format that reports the session's tools at its start."""
    at = args.index("--output-format") + 1
    return [*args[:at], "stream-json", "--verbose", *args[at + 1 :]]


def problem(stdout: str) -> str | None:
    """Why the session that printed `stdout` may not run, or None when it has no tools."""
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("subtype") != "init":
            continue
        tools, servers = event.get("tools"), event.get("mcp_servers")
        if not isinstance(tools, list) or not isinstance(servers, list):
            return "its start event lists no tools field"
        extra = sorted(set(tools) - ALLOWED)
        if extra:
            return f"it is offered tools: {', '.join(extra)}"
        if servers:
            return f"it loads {len(servers)} MCP server(s)"
        return None
    return "it printed no start event"


def session_problem(claude: str, args: list[str]) -> str | None:
    """Start one session with no API key and return `problem` for what it prints."""
    result = subprocess.run(
        [claude, *as_event_stream(args)],
        input="ok",
        env={k: v for k, v in os.environ.items() if k != KEY},
        capture_output=True,
        text=True,
        timeout=TIMEOUT_S,
        check=False,
    )
    return problem(result.stdout)


def main(argv: list[str] | None = None) -> int:
    """Check both kinds of session and return the exit code."""
    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    p.add_argument("--engine-lib", type=Path, default=ENGINE_LIB)
    p.add_argument("--node", default="node")
    p.add_argument("--claude", default="claude")
    a = p.parse_args(argv)
    try:
        sessions = engine_args(a.node, a.engine_lib)
        problems = {
            kind: session_problem(a.claude, args) for kind, args in sessions.items()
        }
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        print(f"tool check could not run: {e}")
        return 1
    failed = [f"the {kind} session: {why}" for kind, why in problems.items() if why]
    print("; ".join(failed) or f"no tools offered to: {', '.join(sessions)}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
