"""What a verify Job's script shares: the `Failed` error and the `main` that reports it.

Typical usage example:

    from flux_job_verify import Failed, main

    def run(env):
        if not env.get("APP_URL"):
            raise Failed("APP_URL is unset")
        return ["..."]

    if __name__ == "__main__":
        sys.exit(main("app-verify", __doc__, run))
"""

import argparse
import os
import sys
from collections.abc import Callable, Mapping

# The socket timeout of each connect, in seconds.
TIMEOUT = 5


class Failed(Exception):
    """A check failed; the message names what is wrong."""


def main(
    name: str,
    doc: str | None,
    run: Callable[[Mapping[str, str]], list[str]],
    argv: list[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> int:
    """Run a verify Job's checks and print one line each, prefixed with the Job's name.

    Args:
        name: The Job's name, which prefixes every line.
        doc: The script's docstring; its first line is the `--help` description.
        run: Runs the checks against the Job's environment and returns one line each.
        argv: The arguments; the Job passes none.
        env: The Job's environment; a test passes its own.

    Returns:
        0 when every check passes, 1 when one raises `Failed`, which goes to stderr.
    """
    parser = argparse.ArgumentParser(description=doc and doc.splitlines()[0])
    parser.parse_args(argv)
    try:
        lines = run(os.environ if env is None else env)
    except Failed as err:
        print(f"{name}: {err}", file=sys.stderr)
        return 1
    for line in lines:
        print(f"{name}: {line}")
    return 0
