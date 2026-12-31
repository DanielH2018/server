"""State records written by land_lib's own record writer, and the status read over them.

The `land.sh --status` tests share these: each writes records through `Transitions` and reads
them back as the deploy UI does.
"""

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass

from deploy_tools.land_lib import land_status, line
from deploy_tools.land_lib.transitions import Transitions

NOW = 1_764_300_000.0


@dataclass
class Tools:
    """The `Boundaries` of a landing on `host`, whose clock reads `t`."""

    host: str
    line: Callable[..., str] | None
    t: float = 0.0

    def now(self) -> float:
        return self.t

    def logger(self, _text: str, /) -> None:
        pass

    def hostname(self) -> str:
        return self.host


def landing(directory, pr, host, entered):
    """A landing on `host` that entered each `(state, at)` in turn, through `Transitions`."""
    tools = Tools(host, line.here(directory))
    writer = Transitions(pr, tools)
    for state, at in entered:
        tools.t = at
        writer.enter(state)
    return writer


def no_verdicts(_host: str) -> list[dict]:
    """A verdict reader for a host whose log is empty, so no test reaches a real host."""
    return []


def printed(lock_dir, hostname="daniel-box", verdicts=no_verdicts) -> dict:
    """The status as `--status` prints it, which is what the deploy UI reads."""
    status = land_status.read(lock_dir, hostname, NOW, verdicts)
    return json.loads(json.dumps(asdict(status)))
