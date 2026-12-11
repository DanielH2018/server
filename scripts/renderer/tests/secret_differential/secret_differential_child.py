"""Run `refused_uses` over the cases on stdin, in a process that imports one renderer tree.

`secret_differential.check` starts this file with `-S -P` and `PYTHONPATH` set to the one tree
it judges, so `renderer` resolves from that tree and from no checkout or site package. Stdin is
a JSON list of `[name, source, entry]`. Stdout is one JSON object mapping each name to
`[error, findings]`: `error` is null, or the reason the source did not parse or the check
raised.
"""

import argparse
import ast
import json
import sys

from renderer.builders.secret_uses import refused_uses

KEYS = {"redis_password"}


def judge(source: str, entry: str | None) -> tuple[str | None, list[str]]:
    """The error and the findings `refused_uses` gives for one case."""
    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        return f"SyntaxError: {error}", []
    try:
        return None, refused_uses(tree, KEYS, entry)
    except Exception as error:
        return f"{type(error).__name__}: {error}", []


if __name__ == "__main__":
    argparse.ArgumentParser(
        description="Run refused_uses over the JSON cases on stdin; print JSON results."
    ).parse_args()
    rows = json.load(sys.stdin)
    json.dump({name: judge(source, entry) for name, source, entry in rows}, sys.stdout)
