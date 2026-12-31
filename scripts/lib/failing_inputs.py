"""The `PROBE-FAILING:` line: what `probe.py health` found failing, by name, for a program.

`probe.py health` prints it when the alert plane fails a tag and every failing input has a name:
a firing alert's `alertname`, or the `instance` of an ingress or extra probe that reads 0. A
failure with no name, such as a probe that stopped reporting or a rollout that did not finish,
prints no line, so a reader that finds none knows nothing it could match.

The landing's health gate reads it to print a `failing:` line for each tag
(`deploy_tools/land_lib/health_gate.py`).

Typical usage example:

    print(render(["PVCFull"]))  # PROBE-FAILING: ["PVCFull"]
    parse(probe_stdout)  # frozenset({"PVCFull"})
"""

import json
from collections.abc import Iterable

PREFIX = "PROBE-FAILING:"


def render(names: Iterable[str]) -> str:
    """The line that carries `names`, sorted and without duplicates."""
    return f"{PREFIX} {json.dumps(sorted(set(names)))}"


def parse(stdout: str) -> frozenset[str]:
    """The names on `stdout`'s line, or none when it holds no line or a malformed one."""
    for line in stdout.split("\n"):
        if line.startswith(PREFIX):
            try:
                names = json.loads(line.removeprefix(PREFIX))
            except ValueError:
                return frozenset()
            if isinstance(names, list) and all(isinstance(n, str) for n in names):
                return frozenset(names)
            return frozenset()
    return frozenset()
