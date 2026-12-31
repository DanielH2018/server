"""The live state records that a host's verdict log shows have ended, for `land.sh --status`.

A landing on another host writes its state record on the turn host over ssh, and stops
writing it after one write fails (`transitions.py`). Such a record can stop short of its
verdict while the landing goes on to end. Its PR lock is free, so the status read cannot tell
its liveness, and without this module the record would read as live for the records' whole
window. `ended` reads the verdict log of the host that wrote each such record
(`verdict_log.py`, through `probe_lib/landing_verdicts.read_other`) and ends the record
whose verdict was logged after its last state.
"""

import re
from collections.abc import Callable, Iterable
from dataclasses import Field, dataclass, replace
from typing import Any, ClassVar, Protocol

from deploy_tools.land_lib.core.landing_state import State
from deploy_tools.land_lib.outcome import next_action
from diagnostics.probe_lib import landing_verdicts
from lib import observability


class Record(Protocol):
    """The fields of `land_status.Record` this module reads; a dataclass, so `replace` works."""

    __dataclass_fields__: ClassVar[dict[str, Field[Any]]]

    @property
    def pr(self) -> str: ...
    @property
    def host(self) -> str: ...
    @property
    def state(self) -> str: ...
    @property
    def since(self) -> float: ...
    @property
    def history(self) -> tuple[tuple[str, float], ...]: ...


_VERDICT_LINE = re.compile(r"VERDICT: (\S+) \(")
# Under the deploy UI's 20 s budget for the whole `--status` read (`deploy_ui_states.STATUS_TIMEOUT_S`).
VERDICTS_TIMEOUT_S = 8


@dataclass(frozen=True)
class Logged:
    """One landing's line in a verdict log (`verdict_log.parse`)."""

    pr: str
    at: int
    rc: int
    line: str
    cause: str

    @classmethod
    def parse(cls, entry: dict) -> "Logged":
        """The line from the dict `verdict_log.parse` gives, which carries every field."""
        return cls(entry["pr"], entry["at"], entry["rc"], entry["line"], entry["cause"])


def ended_by_log[R: Record](record: R, entry: Logged) -> R | None:
    """`record` as it reads at its verdict, when `entry` logged the verdict of its landing.

    Args:
        record: A live record.
        entry: The newest line of the verdict log of the host that wrote `record`, for
            the same PR.

    Returns:
        None unless `entry` names a `VERDICT:` and was logged no earlier than the second
        `record` entered its state, so a verdict of an earlier landing of the PR never ends
        a later one. The verdict's tags are not logged, so the record names none.
    """
    found = _VERDICT_LINE.match(entry.line)
    if entry.pr != record.pr or found is None or entry.at < int(record.since):
        return None
    verdict = found.group(1)
    then = next_action(verdict, entry.cause, entry.rc)
    return replace(
        record,
        state=State.VERDICT,
        since=float(entry.at),
        history=(*record.history, (record.state, record.since)),
        progress=None,
        verdict=verdict,
        reason="",
        cause=entry.cause,
        tags=(),
        failed=(),
        next=then or "",
    )


def logged_verdicts(host: str) -> list[dict]:
    """The newest verdict-log line of each PR on `host`, read over ssh.

    Raises:
        observability.Unreadable: `host` did not answer within `VERDICTS_TIMEOUT_S`.
    """
    return landing_verdicts.read_other(host, timeout=VERDICTS_TIMEOUT_S)


def ended[R: Record](
    records: Iterable[R],
    unknown: set[str],
    verdicts: Callable[[str], list[dict]],
) -> dict[str, R]:
    """Each record of a PR in `unknown` whose host's verdict log ended its landing, by PR.

    Args:
        records: The live records.
        unknown: The PRs whose landing's liveness the read cannot tell.
        verdicts: Reads a host's log as `logged_verdicts` does. Each host is read once, and
            a host that does not answer ends nothing.
    """
    logs: dict[str, dict[str, Logged]] = {}
    found = {}
    for r in records:
        host = r.host.split(".")[0]
        if r.pr not in unknown or host not in landing_verdicts.LANDING_HOSTS:
            continue
        if host not in logs:
            try:
                logs[host] = {e["pr"]: Logged.parse(e) for e in verdicts(host)}
            except observability.Unreadable:
                logs[host] = {}
        entry = logs[host].get(r.pr)
        moved = ended_by_log(r, entry) if entry else None
        if moved:
            found[r.pr] = moved
    return found
