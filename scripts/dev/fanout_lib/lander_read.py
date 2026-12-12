"""The read of the server lander's logs and rulings for the PRs it lands, one call on its host.

`status.with_lander_verdicts` runs `lander_command` on the landing host and reads the reply
through `lander_logs` and `lander_rulings`.
"""

import json
import re
from collections.abc import Sequence

LANDER_LOGS = "$HOME/.local/state/fanout-server-lander/logs"
# The line `lander_command` prints for a PR whose newest lander log exists.
LANDER_LOG = "LANDER-LOG:"
# `probe_lib/lander.py:UNIT` names the same unit.
LANDER_UNIT = "homelab-claude-fanout-server-lander.service"
RULINGS = "lander-rulings"
# Journal lines read back. A pass prints one per open candidate PR, and two passes are needed.
RULING_LINES = 200
_RULING = re.compile(r"^#(\d+) batch \S+: (.+)$")
INELIGIBLE = "ineligible, "


def lander_command(prs: Sequence[str]) -> str:
    """Print the `LAND-RESULT:` and `VERDICT:` lines of each PR's newest server-lander log.

    One block per PR, opened by `=== <pr>`: empty with no log, a `LANDER-LOG:` line alone
    while that landing has no result. A last
    block, `=== lander-rulings`, holds the lander unit's state and invocation id, then the
    journal lines the lander printed about these PRs, as JSON. No output at all means this
    user has no lander log directory.
    """
    reads = "; ".join(
        f"echo '=== {pr}'; f=$(ls {LANDER_LOGS}/land{pr}-*.log 2>/dev/null | tail -n 1); "
        f'[ -z "$f" ] || {{ echo "{LANDER_LOG} $f"; grep -h \'^LAND-RESULT:\\|^VERDICT:\' "$f"; }}'
        for pr in prs
    )
    rulings = (
        f"echo '=== {RULINGS}'; "
        f"systemctl show -p ActiveState -p InvocationID {LANDER_UNIT}; "
        f"journalctl -u {LANDER_UNIT} -o json -n {RULING_LINES} --no-pager "
        "--output-fields=MESSAGE,_SYSTEMD_INVOCATION_ID 2>/dev/null "
        f'| grep -E \'"MESSAGE":"#({"|".join(prs)}) \''
    )
    return f"if [ -d {LANDER_LOGS} ]; then {reads}; {rulings}; fi"


def lander_logs(stdout: str) -> dict[str, str]:
    """`lander_command`'s reply as block name -> its lines: each PR number, and `RULINGS`."""
    logs = {}
    for chunk in re.split(r"(?m)^=== ", stdout)[1:]:
        pr, _, lines = chunk.partition("\n")
        logs[pr.strip()] = lines
    return logs


def lander_rulings(block: str) -> dict[str, str]:
    """PR number -> why the lander's newest pass ruled that PR ineligible.

    Args:
        block: the `RULINGS` block of `lander_command`'s reply.

    Returns:
        The reason from the newest line about each PR, for a PR that line rules ineligible.
        A PR the newest pass did not name has left the lander's candidates and has no entry,
        unless that pass still runs and may not have reached it.
    """
    props, newest = {}, {}
    for line in block.splitlines():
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
        pr: ruling.removeprefix(INELIGIBLE)
        for pr, (invocation, ruling) in newest.items()
        if ruling.startswith(INELIGIBLE)
        and (running or invocation == props.get("InvocationID"))
    }
