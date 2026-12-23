"""A `findings.py` that runs no process, for the backprop tests."""

import json
import subprocess
from dataclasses import asdict

from dev.backprop_lib.register import Issue


class FakeFindings:
    """Answers `history` from `hits`, and records each write in order.

    Attributes:
        hits: each search term's hits; a term it lacks has none, and None fails the search.
        writes: each write's verb and its subject: an `open`'s title, else the issue number.
    """

    def __init__(self, hits: dict[str, list[Issue] | None]) -> None:
        self.hits = hits
        self.writes: list[tuple[str, str]] = []

    def __call__(
        self, verb: str, *args: str, repo: str | None = None
    ) -> subprocess.CompletedProcess:
        code, out = 0, ""
        if verb == "history":
            found = self.hits.get(args[0], [])
            code, out = (
                (1, "")
                if found is None
                else (0, json.dumps([asdict(i) for i in found]))
            )
        elif verb == "show":
            out = json.dumps({"comments": []})
        else:
            subject = args[args.index("--title") + 1] if verb == "open" else args[0]
            self.writes.append((verb, subject))
        return subprocess.CompletedProcess([verb, *args], code, out, "")
