"""What the daniel-box timer ruled about each server batch's PR, passed through its journal.

`autoland.run` ends a pass's rulings with `rulings_line`. `status.with_rulings` runs
`rulings_command` on the landing host and reads the reply through `rulings`. The journal carries
the line because the agent user, who may coordinate batches, cannot read the operator's home.
"""

import dataclasses
import json
from collections.abc import Mapping

from dev.fanout_lib.pr_hold import Hold

UNIT = "homelab-claude-fanout-server-lander.service"
_LINE = "rulings "
# Six passes. A timer that stopped longer ago than this rules on nothing.
SINCE = "-1h"


def rulings_line(ruled: Mapping[str, Hold]) -> str:
    """The one line that carries a pass's rulings: PR number to hold, as JSON."""
    holds = {pr: dataclasses.asdict(hold) for pr, hold in ruled.items()}
    return f"{_LINE}{json.dumps(holds)}"


def rulings_command() -> str:
    """Print the newest pass's `rulings_line`, or nothing when no recent pass printed one."""
    return (
        f"journalctl -u {UNIT} -o cat --since={SINCE} --no-pager 2>/dev/null "
        f"| grep '^{_LINE}' | tail -n 1"
    )


def rulings(stdout: str) -> dict[str, Hold]:
    """PR number -> its hold, from `rulings_command`'s reply.

    A PR with no entry was not open when the pass read GitHub, or left its record window.
    """
    try:
        ruled = json.loads(stdout.removeprefix(_LINE))
    except ValueError:
        return {}
    if not isinstance(ruled, dict):
        return {}
    return {str(pr): Hold.parse(hold) for pr, hold in ruled.items()}
