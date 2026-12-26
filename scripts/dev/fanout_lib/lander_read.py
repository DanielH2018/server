"""The read of what the daniel-box timer ruled about each server batch's PR, one call on its host.

`status.with_rulings` runs `rulings_command` on the landing host and reads the reply through
`rulings`. `autoland.run` prints the lines, with this module's two words.
"""

import json
import re
from collections.abc import Sequence

UNIT = "homelab-claude-fanout-server-lander.service"
# Journal lines read back. A pass prints one per open candidate PR, and two passes are needed.
RULING_LINES = 200
ELIGIBLE = "eligible, its coordinator lands it"
# `pipeline_timeline.py:_HOLD` reads the same word.
INELIGIBLE = "ineligible, "
_RULING = re.compile(r"^#(\d+) batch \S+: (.+)$")


def rulings_command(prs: Sequence[str]) -> str:
    """Print the unit's state and invocation id, then its journal lines about `prs`, as JSON."""
    return (
        f"systemctl show -p ActiveState -p InvocationID {UNIT}; "
        f"journalctl -u {UNIT} -o json -n {RULING_LINES} --no-pager "
        "--output-fields=MESSAGE,_SYSTEMD_INVOCATION_ID 2>/dev/null "
        f'| grep -E \'"MESSAGE":"#({"|".join(prs)}) \''
    )


def rulings(stdout: str) -> dict[str, str]:
    """PR number -> why the newest pass ruled the PR ineligible, or "" for an eligible one.

    Args:
        stdout: `rulings_command`'s reply.

    Returns:
        The ruling from the newest line about each PR. A PR the newest pass did not name has
        merged, closed or left the pass's record window, and has no entry, unless that pass
        still runs and may not have reached it.
    """
    props, newest = {}, {}
    for line in stdout.splitlines():
        if not line.startswith("{"):
            name, _, value = line.partition("=")
            props[name] = value
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        found = _RULING.match(str(entry.get("MESSAGE") or ""))
        if found:
            newest[found.group(1)] = (
                entry.get("_SYSTEMD_INVOCATION_ID"),
                found.group(2),
            )
    running = props.get("ActiveState") in ("active", "activating")
    return {
        pr: ruling.removeprefix(INELIGIBLE) if ruling.startswith(INELIGIBLE) else ""
        for pr, (invocation, ruling) in newest.items()
        if running or invocation == props.get("InvocationID")
    }
