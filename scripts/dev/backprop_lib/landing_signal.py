"""The landing signal: a non-settled landing verdict that recurs across PRs.

It reads every PR's newest landing record on both landing hosts, through
`probe.py landing-verdicts`' own `gather`, and counts the distinct PRs whose final verdict in the
window was each failing verdict. A verdict that several PRs end on points at the pipeline, not
at one PR, so it is cited at its member of `land_lib/outcome.py:Verdict`. A landing whose
recorded cause says it ended on the PR or on a hold, rather than on the pipeline, is not
counted (`NOT_FAILURE_CAUSES`).

One verdict is one gap, whatever its causes, so the finding's title and budget stay the
verdict's. Its detail counts the PRs by cause and cites each cause at its member of
`land_lib/outcome.py:Cause`, because the causes of one verdict have different owners and
remedies. A record with no cause counts as `unrecorded`: one whose verdict carries no cause,
such as a `ci-timeout`, or one written before its landing path recorded a cause. A host wait's
failed reconcile records `reconcile-held`.

`backprop.py landings` names the PRs each gap counts, and counts by cause the failing landings
it leaves out, so the PRs it counts never have to be inferred from `probe.py landing-verdicts`,
which lists every verdict.
"""

import re
import socket
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime

from deploy_tools.land_lib import outcome
from dev.backprop_lib import register
from dev.backprop_lib.register import Budget, Gap, Outcome
from diagnostics.probe_lib import landing_verdicts

WINDOW_DAYS = 7
# Distinct PRs in WINDOW_DAYS that end on one failing verdict before it is a gap.
PR_BUDGET = 3
# Verdicts that are not a failure of the pipeline: a landing that deployed, stopped a workload
# its PR declared, had nothing to deploy, or waits on a host that applies it later; and the two that describe the PR itself,
# its conflict with master or its own red CI.
NOT_FAILURES = frozenset(
    {
        outcome.Verdict.SETTLED,
        outcome.Verdict.INTENDED_OUTAGE,
        outcome.Verdict.NOTHING_TO_DEPLOY,
        outcome.Verdict.DEFERRED,
        outcome.Verdict.MERGE_CONFLICT,
        outcome.Verdict.PR_CI_RED,
    }
)
# DECIDED: a held promotion is not counted. One DEPLOY_HOLD ends every PR merged while it
# stands, so one hold read as five failures in a week, and the failure that set it (a soak, a
# reconcile) is counted on its own landing. A refusal for a missing approval or a closed PR
# describes the PR, like MERGE_CONFLICT above.
NOT_FAILURE_CAUSES = outcome.PROMOTION_CAUSES | {
    outcome.Cause.NEEDS_APPROVAL,
    outcome.Cause.PR_CLOSED,
}
WHAT = "landing verdict(s) over their weekly PR budget, last 7d"
SCOPE = "land.sh"
# Beside `refused`, this exit merged nothing and asks for a re-run. Beside any other verdict it is
# a wait that ran out.
_GAVE_UP_RC = 75
_VERDICT = re.compile(r"^VERDICT: (\S+)")
OUTCOME_PATH = "scripts/deploy_tools/land_lib/outcome.py"


class Unreadable(Exception):
    """A landing host's verdict log could not be read, so the counts would be partial."""


@dataclass(frozen=True)
class Landing:
    """One PR's newest landing record.

    Attributes:
        pr: the PR number.
        at: epoch seconds it was recorded.
        rc: the landing's exit code.
        line: the `VERDICT:` line.
        host: the host that recorded it.
        cause: the landing's `outcome.Cause`, or "" for none or a record that predates it.
    """

    pr: str
    at: float
    rc: int
    line: str
    host: str
    cause: str = ""

    @property
    def verdict(self) -> str | None:
        m = _VERDICT.match(self.line)
        return m.group(1) if m else None


def parse(rows: list[dict]) -> list[Landing]:
    """`landing_verdicts.gather`'s rows as `Landing`s, dropping one with no time. Pure."""
    return [
        Landing(
            str(r.get("pr", "")),
            float(r["at"]),
            int(r.get("rc") or 0),
            str(r.get("line", "")),
            str(r.get("host", "?")),
            str(r.get("cause") or ""),
        )
        for r in rows
        if r.get("at") is not None
    ]


def member_cite(value: str, text: str) -> str | None:
    """The `path:line` of the member whose value is `value` in `outcome.py`'s text, or None. Pure.

    A `Verdict` and a `Cause` never share a value, so one search serves both.
    """
    m = re.search(rf'^\s+\w+ = "{re.escape(value)}"$', text, re.MULTILINE)
    return f"{OUTCOME_PATH}:{text.count(chr(10), 0, m.start()) + 1}" if m else None


def _failing(rows: list[Landing], now: float) -> list[Landing]:
    """The window's landings that ended on a failing verdict, whatever their cause. Pure."""
    return [
        r
        for r in rows
        if r.verdict is not None
        and not (r.rc == _GAVE_UP_RC and r.verdict == outcome.Verdict.REFUSED)
        and now - r.at <= WINDOW_DAYS * 86400
        and r.verdict not in NOT_FAILURES
    ]


def _gap_hits(rows: list[Landing], now: float) -> dict[str, list[Landing]]:
    """Each verdict that ended at least PR_BUDGET counted PRs, to those PRs newest first. Pure."""
    by_verdict: dict[str, list[Landing]] = {}
    for row in _failing(rows, now):
        if row.cause not in NOT_FAILURE_CAUSES:
            by_verdict.setdefault(str(row.verdict), []).append(row)
    return {
        verdict: sorted(hits, key=lambda r: r.at, reverse=True)
        for verdict, hits in by_verdict.items()
        if len(hits) >= PR_BUDGET
    }


def counted_notes(rows: list[Landing], now: float) -> list[str]:
    """One line per gap naming the PRs it counts, then the left-out landings by cause. Pure.

    Args:
        rows: each PR's newest record.
        now: epoch seconds the window ends.
    """
    lines = [
        f"landing-{verdict} counts {', '.join(f'#{r.pr}' for r in hits)}"
        for verdict, hits in sorted(_gap_hits(rows, now).items())
    ]
    left_out = Counter(
        r.cause for r in _failing(rows, now) if r.cause in NOT_FAILURE_CAUSES
    )
    if left_out:
        lines.append(
            "not counted: "
            + ", ".join(f"{n} {cause}" for cause, n in sorted(left_out.items()))
        )
    return lines


def find_gaps(rows: list[Landing], now: float, outcome_text: str = "") -> list[Gap]:
    """The failing verdicts that ended at least PR_BUDGET distinct PRs in the window. Pure.

    Args:
        rows: each PR's newest record.
        now: epoch seconds the window ends.
        outcome_text: `outcome.py`'s source, for the citation.
    """
    gaps = []
    for verdict, hits in _gap_hits(rows, now).items():
        cite = member_cite(verdict, outcome_text)
        gaps.append(
            Gap(
                name=f"landing-{verdict}",
                scope=SCOPE,
                suffix=register.TITLE_SUFFIXES["landings"],
                starts=tuple(r.at for r in hits),
                budget=PR_BUDGET,
                severity="medium",
                detail=_detail(verdict, hits, now, cite, outcome_text),
                cite=cite,
                verify=f"`backprop.py landings` no longer lists landing-{verdict}",
                domain="cicd",
            )
        )
    gaps.sort(key=lambda g: (-g.count, g.name))
    return gaps


def _by_cause(hits: list[Landing], outcome_text: str) -> list[str]:
    """One line per cause among `hits`, most PRs first, each cited at its `Cause` member."""
    lines = []
    counts = Counter(r.cause for r in hits)
    for cause, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        cite = member_cite(cause, outcome_text) if cause else None
        where = f", declared at `{cite}`" if cite else ""
        lines.append(f"- cause {cause or 'unrecorded'}: {n} PR(s){where}")
    return lines


def _detail(
    verdict: str, hits: list[Landing], now: float, cite: str | None, outcome_text: str
) -> str:
    until = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d %H:%M")
    rows = [
        f"- #{r.pr} on {r.host}, "
        f"{datetime.fromtimestamp(r.at, UTC).strftime('%m-%d %H:%M')}, "
        f"cause {r.cause or 'unrecorded'}: `{r.line[:160]}`"
        for r in hits[:15]
    ]
    return "\n".join(
        [
            f"{len(hits)} PRs ended their landing on `VERDICT: {verdict}` in the "
            f"{WINDOW_DAYS} days to {until} UTC. Its budget is {PR_BUDGET} PRs. Each PR counts "
            "once, by its newest landing, so a PR that later settled is not counted.",
            "",
            *_by_cause(hits, outcome_text),
            "",
            *rows,
            "",
            f"The verdict is declared at `{cite}`." if cite else "",
            "",
            "To list the PRs it counts, run `uv run python scripts/dev/backprop.py landings`. "
            "`probe.py landing-verdicts --all` lists every verdict, the landings a hold or "
            "the PR itself ended included. For an unrecorded cause, read the PR's landing log.",
        ]
    )


def run(budget: Budget, now: float) -> Outcome:
    """Settle the window's recurring landing verdicts."""
    rows, unread = landing_verdicts.gather(socket.gethostname().split(".")[0])
    if unread:
        raise Unreadable(f"landing verdicts unread on {', '.join(unread)}")
    text = (register.REPO / OUTCOME_PATH).read_text()
    landings = parse(rows)
    out = register.settle("landings", find_gaps(landings, now, text), budget)
    out.notes = counted_notes(landings, now)
    return out
