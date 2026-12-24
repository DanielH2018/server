"""What the Landings board reads: one logfmt line per landing, from a Ledger of stamps.

It sums where a landing's time went, once, at the end: how long the merge took to arrive,
how long master CI took after it, the deploy. `transitions.py` writes each state as the
landing enters it, so a landing that dies before this line still leaves its history.

`cause` is a one-token reason beside a `deploy-failed` verdict: `tag-miss`, `promote-held`,
`soak-failed`, or `reconcile-held` for a host whose failed reconcile holds its updates. Four other verdicts carry one
too. `unhealthy` carries `outside-diff` when the PR's diff reached no unhealthy tag. `deferred` carries `promote-timeout` for a promotion wait that no promotion covered in
time, `gate-unreadable` or `gate-stale` for a health gate that graded nothing,
`gate-unreadable` also for a promotion wait on a host with no kubectl or kubeconfig, and
`updater-not-due` for a host whose updater the operator must start. `ci-red` carries `own-red`,
and `refused` carries `landing-live`, `master-moved` for landing code or a tested base that
master moved past, `head-stale` for such a base under a head the caller pinned,
`checkout-behind` for a lander unit whose checkout holds older landing code, `read-failed` for a GitHub read or a fetch that a re-run may pass,
`needs-approval` or `pr-closed`. `outcome.Cause` says what each means.
Every other verdict leaves it empty. The Landings board's cause panel selects `cause!=""`, so it
counts those beside the `deploy-failed` causes. The verdict alone cannot tell
a tag nothing applies from a held promotion, so `cause` lets the board split
them. Its vocabulary is `outcome.Cause` and it is checked HERE, on assignment,
because the board groups by the field: a value invented at one of the writing sites
becomes a bar on the dashboard, and nothing downstream would reject it.
"""

import re
import sys
from dataclasses import dataclass

from deploy_tools.land_lib.outcome import (
    CAUSES,
    Cause,
    Ending,
    Next,
    Outcome,
    next_action,
)

from lib import host_modules
from host_lib import logfmt, parse_logfmt


@dataclass
class Ledger:
    """The stamps and labels the annotation is built from. Phases write; annotation reads."""

    pr: str
    # This process's start. The merge budgets and `LAND_DEADLINE` count from it, so a fresh
    # checkout's landing gets budgets of its own.
    t_start: float
    # Seconds the parent landing had run before a fresh checkout continued it
    # (`fresh.LEDGER_ENV`). Only the annotation adds them, to `wait_merge` and `total`.
    inherited_s: int = 0
    # Whether this landing continues a parent's, whose state record it has to end.
    continues: bool = False
    t_merged: float | None = None
    t_ci: float | None = None
    t_deploy: float | None = None
    merge_sha: str = ""
    verdict: str = ""
    cause: str = ""
    tags_label: str = ""
    # `tags_label` cannot give the owner, since it holds every tag the promotion carried.
    hold_sha: str = ""
    hold_owner: str = ""
    # The master commit a `checkout-behind` landing's checkout has to carry.
    needs: str = ""
    # Seconds this landing stood waiting for the landing turn, every ask counted (`turn._wait`),
    # the parent's too when a fresh checkout continues it (`fresh.LEDGER_ENV`).
    turn_wait: int | None = None
    # PRs the run this landing gave its draft in the turn tested, its own included (`batch.form`).
    batch: int | None = None
    # Seconds this landing waited in line for a serial landing to end (`slots._wait_out`).
    serial_wait: int = 0
    # Seconds this serial PR gave the turn back to the drafts in the line (`slots._wait_out`).
    yield_wait: int = 0
    # For a PR another landing's batch merged, the seconds from the start of the batch run that
    # tested its head to its merge, as the holder wrote them beside `merged` (`line.Answer`).
    # `turn_wait` counts them too; `turn_wait` less these is the landing's queue wait.
    batched: int | None = None
    # Seconds this landing waited in the turn for the verdicts of the landings past their merge
    # (`slots._wait_out`). Its hold of the turn counts them too.
    drain_wait: int = 0

    def __setattr__(self, name: str, value: object) -> None:
        """Coerce a `cause` outside `outcome.CAUSES` to `Cause.INVALID`; "" is no cause.

        Coerced and warned, not raised: this is written after the deploy ran, and a
        vocabulary typo must not turn a finished landing into a traceback with no
        `VERDICT:` line. The board then shows one `invalid-cause` bar to chase.
        """
        if name == "cause" and value and value not in CAUSES:
            print(
                f"land: unknown ledger cause {value!r}, recording as invalid-cause",
                file=sys.stderr,
            )
            value = Cause.INVALID
        super().__setattr__(name, value)

    def tags(self) -> tuple[str, ...]:
        """The tags `tags_label` lists, none for an empty label."""
        return tuple(t for t in self.tags_label.split(",") if t)

    def ending(self, rc: int) -> Ending:
        """What the state record names beside this ledger's verdict, for a landing that exited `rc`.

        `next` is the verdict's `outcome.NEXT` row. A ledger with no verdict, which the record
        names `aborted`, has no row: its `next` is `rerun` once the PR merged, because nothing
        graded that deploy, and "" before the merge.
        """
        action = next_action(self.verdict or None, self.cause, rc)
        if not self.verdict and self.t_merged is not None:
            action = Next.RERUN
        return Ending(self.cause, self.tags(), action or "")


# The event of the annotation line, which the Landings board selects with `|= "event=landing"`.
EVENT = "landing"
# The machine line land.sh prints just above its `VERDICT:` line. `detach.result_in` reads it.
RESULT_PREFIX = "LAND-RESULT:"


def result_line(ledger: Ledger, outcome: Outcome) -> str:
    """`LAND-RESULT: verdict=.. cause=.. exit=.. pr=.. sha=.. tags=<count> hold_sha=.. hold_owner=.. merge=.. next=.. needs=..`.

    A field the landing never reached reads `-`, so every value is one bare token. `sha` is
    the merge commit's first 8 characters and `merge` is all of it. `hold_sha` and
    `hold_owner` are set beside cause `promote-held` only. `next` is the landing's
    `outcome.NEXT` row. `needs` is set beside cause `checkout-behind` only.
    """
    fields = {
        "verdict": outcome.verdict or "-",
        "cause": ledger.cause or "-",
        "exit": outcome.rc,
        "pr": ledger.pr or "-",
        "sha": ledger.merge_sha[:8] or "-",
        "tags": len(ledger.tags()),
        "hold_sha": ledger.hold_sha or "-",
        "hold_owner": ledger.hold_owner or "-",
        "merge": ledger.merge_sha or "-",
        "next": next_action(outcome.verdict, ledger.cause, outcome.rc) or "-",
        "needs": ledger.needs or "-",
    }
    return f"{RESULT_PREFIX} {logfmt(fields)}"


def _phase(a: float | None, b: float | None) -> str:
    return "" if a is None or b is None else str(int(b - a))


def _count(n: int | None) -> str:
    return "" if n is None else str(n)


def annotation_line(ledger: Ledger, rc: int, total: float) -> str:
    """The logfmt record, quoted by `host_lib.logfmt`; an unreached stamp leaves its field empty.

    `total` is this process's seconds. `wait_merge` and `total` both add `inherited_s`, so a
    fresh checkout's line counts from its parent's start.
    """
    return logfmt(
        {
            "event": EVENT,
            "pr": ledger.pr or "unknown",
            "sha": ledger.merge_sha[:8],
            "verdict": ledger.verdict or "aborted",
            "cause": ledger.cause,
            "exit": rc,
            "wait_merge": _phase(ledger.t_start - ledger.inherited_s, ledger.t_merged),
            "wait_ci": _phase(ledger.t_merged, ledger.t_ci),
            "deploy": _phase(ledger.t_ci, ledger.t_deploy),
            "total": int(total) + ledger.inherited_s,
            "tags": ledger.tags_label or "none",
            "turn_wait": _count(ledger.turn_wait),
            "batch": _count(ledger.batch),
            "serial_wait": ledger.serial_wait,
            "yield_wait": ledger.yield_wait,
            "batched": _count(ledger.batched),
            "drain_wait": ledger.drain_wait,
        }
    )


# A syslog line under the annotation's tag, as Loki stores it.
_SYSLOG = re.compile(r"^\S+ \S+ landing-annotation(?:\[\d+\])?: (?P<msg>.*)$")


@dataclass(frozen=True)
class LedgerLine:
    """One landing's annotation line, read back from syslog.

    Attributes:
        turn_wait, wait_merge, batched: The line's fields of those names, None when empty.
            `wait_merge` is empty for a landing that merged nothing.
    """

    pr: str
    turn_wait: int | None
    wait_merge: int | None
    batched: int | None


def _seconds(fields: dict[str, str], name: str) -> int | None:
    value = fields.get(name, "")
    return int(value) if value.isdigit() else None


def read_annotations(lines: list[str]) -> list[LedgerLine]:
    """The annotation lines among the syslog lines `lines`, in order; any other line is skipped."""
    found = []
    for line in lines:
        m = _SYSLOG.match(line)
        fields = parse_logfmt(m["msg"]) if m else {}
        if fields.get("event") != EVENT:
            continue
        found.append(
            LedgerLine(
                pr=fields.get("pr", ""),
                turn_wait=_seconds(fields, "turn_wait"),
                wait_merge=_seconds(fields, "wait_merge"),
                batched=_seconds(fields, "batched"),
            )
        )
    return found
