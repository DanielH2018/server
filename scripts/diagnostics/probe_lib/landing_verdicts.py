"""`probe.py landing-verdicts [<pr> ...]` — the newest recorded `VERDICT:` line of each landed PR.

Orchestrators read a landing's verdict by grepping the harness's background-task output files,
over 60 times in five sessions. Those files are harness internals and disappear with
the session. This reads `land_lib/verdict_log.py`'s record instead, which every landing appends
to as it exits.

BOTH HOSTS, ONE CALL. The record is per user and per host. A landing records on the landing
host, and on another host when that one was down or the agent user asked there. So one call reads this host's file and the file of
every other host in `LANDING_HOSTS`, each through one `host_reader.read_host`, which is one
ssh call however many PRs are asked about. Each row names the host that recorded it, and a PR
both hosts recorded shows its newer record. The read of another host is the file of the user
ssh logs in as, at the default path: `$LAND_VERDICT_LOG` and `$XDG_STATE_HOME` move only this
host's file.

A HOST THAT DOES NOT ANSWER IS NOT AN EMPTY RECORD. The rows that were read still print, and
a `note:` line names the host that was not. A PR with no row among the hosts that answered
then has no answer: the command says so and exits 75, never "no verdict".

Without `<pr>` the first line counts the newest `--limit` PRs by host and by exit code, and
the rows below it are the landings that exited non-zero. `--all` lists every one.

Exit code: 1 when a named PR has no record on any host, 75 when a host that might hold
it did not answer, and 0 otherwise.
"""

import argparse
import json
import socket
import time
from collections.abc import Callable

from diagnostics.probe_lib.cli_parser import Subcommand
from deploy_tools.land_lib import verdict_log
from diagnostics.probe_lib import host_reader
from lib import observability
from lib.exit_codes import PROBE_FAILED, PROBE_OK, PROBE_UNREADABLE
from lib.estate import Estate

# A landing runs from a checkout of this repo.
LANDING_HOSTS = tuple(
    h for h in Estate().hosts() if Estate().vars(h)["has_repo_checkout"]
)
# Where `verdict_log.default_path` puts the record for a user with no override set.
REMOTE_PATH = "~/.local/state/homelab/landing-verdicts.jsonl"
READ_TIMEOUT_S = 20


def read_other(
    host: str,
    read_host: Callable[..., dict] = host_reader.read_host,
    timeout: float = READ_TIMEOUT_S,
) -> list[dict]:
    """The newest record of each PR in `host`'s file, read over ssh; none when it has no file.

    Args:
        timeout: The seconds the read may take before it counts as no answer.

    Raises:
        observability.Unreadable: the host did not answer, or the file exists and could not be read.
    """
    doc = read_host({"files": [REMOTE_PATH]}, host, timeout=timeout)
    got = (doc.get("files") or {}).get(REMOTE_PATH) or {}
    if got.get("status") == "absent":
        return []
    if got.get("status") != "ok":
        raise observability.Unreadable(
            f"could not read {REMOTE_PATH} on {host}: {got.get('error') or 'no status'}"
        )
    return verdict_log.parse(got.get("text") or "")


def gather(
    here: str, others: Callable[[str], list[dict]] = read_other
) -> tuple[list[dict], list[str]]:
    """Every PR's newest record across the landing hosts, and the hosts that did not answer.

    Args:
        here: this host's short name, whose file is read directly.
        others: reads another host's records, as `read_other` does.

    Returns:
        The records newest first, each carrying the `host` that recorded it, and the names
        of the hosts whose read failed.
    """
    rows = [{**e, "host": here} for e in verdict_log.latest()]
    unread = []
    for host in LANDING_HOSTS:
        if host == here:
            continue
        try:
            rows += [{**e, "host": host} for e in others(host)]
        except observability.Unreadable:
            unread.append(host)
    newest: dict[str, dict] = {}
    for row in sorted(rows, key=lambda e: e["at"]):
        newest[row["pr"]] = row
    return sorted(newest.values(), key=lambda e: e["at"], reverse=True), unread


def format_row(entry: dict) -> str:
    """`#<pr>  <UTC time>  rc=<n>  <host>  <line>`, one landing to a line."""
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(entry["at"]))
    return (
        f"#{entry['pr']}  {stamp}  rc={entry['rc']}  {entry['host']}  {entry['line']}"
    )


def _count_line(entries: list[dict], listed: int, show_all: bool) -> str:
    by_host: dict[str, int] = {}
    for e in entries:
        by_host[e["host"]] = by_host.get(e["host"], 0) + 1
    hosts = ", ".join(f"{n} on {h}" for h, n in sorted(by_host.items()))
    failed = sum(1 for e in entries if e["rc"] != 0)
    line = f"{len(entries)} landing verdict(s)" + (f": {hosts}" if hosts else "")
    line += f"; {len(entries) - failed} exited 0, {failed} did not"
    if listed < len(entries) and not show_all:
        line += "; --all lists every row"
    return line


def run_landing_verdicts(
    ns: argparse.Namespace,
    here: str = "",
    others: Callable[[str], list[dict]] = read_other,
) -> int:
    """Print the newest record of each PR, newest first, or of each of `ns.prs`; the exit code."""
    here = here or socket.gethostname().split(".")[0]
    entries, unread = gather(here, others)
    prs = list(dict.fromkeys(pr.lstrip("#") for pr in ns.prs))
    entries = [e for e in entries if e["pr"] in prs] if prs else entries[: ns.limit]
    missing = [pr for pr in prs if pr not in {e["pr"] for e in entries}]
    rc = (PROBE_UNREADABLE if unread else PROBE_FAILED) if missing else PROBE_OK
    if ns.json:
        print(json.dumps(entries))
        return rc
    read = [h for h in dict.fromkeys((here, *LANDING_HOSTS)) if h not in unread]
    lines = []
    if prs:
        lines += [format_row(e) for e in entries]
        for pr in missing:
            if unread:
                lines.append(
                    f"PR #{pr} has no landing verdict on {' or '.join(read)}, and that is "
                    "not an answer while a host is unread"
                )
            else:
                lines.append(
                    f"no landing verdict recorded for PR #{pr} on {' or '.join(read)}"
                )
    else:
        shown = entries if ns.all else [e for e in entries if e["rc"] != 0]
        lines.append(_count_line(entries, len(shown), ns.all))
        lines += [format_row(e) for e in shown]
    lines += [
        f"note: {host} did not answer, so its landing verdicts are not shown"
        for host in unread
    ]
    print("\n".join(lines))
    return rc


def _arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "prs", nargs="*", metavar="pr", help="only these PRs' newest verdicts"
    )
    parser.add_argument(
        "--limit", type=int, default=20, help="PRs to count without PR (default 20)"
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="list every counted PR, not only the landings that exited non-zero",
    )
    parser.add_argument("--json", action="store_true", help="the records as JSON")


LANDING_VERDICTS = Subcommand(
    name="landing-verdicts",
    summary="the newest recorded VERDICT line of each landed PR, without grepping task "
    "output (exit 1 when a named PR has none)",
    help="the newest recorded VERDICT line of each PR landed on either k3s host, with the "
    "host that recorded it; exit 1 when a named PR has no record, 75 when a host that might hold it "
    "did not answer",
    arguments=_arguments,
    run=run_landing_verdicts,
    dry_run=False,
)
