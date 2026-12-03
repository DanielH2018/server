"""The landing signal: a non-settled landing verdict that recurs across PRs.

It reads every PR's newest landing record on both landing hosts, through
`probe.py landing-verdicts`' own `gather`, and counts the distinct PRs whose final verdict in the
window was each failing verdict. A verdict that several PRs end on points at the pipeline, not
at one PR, so it is cited at its member of `land_lib/outcome.py:Verdict`.
"""

import re
import socket
from datetime import UTC, datetime

from deploy_tools.land_lib import outcome
from dev.backprop_lib import register
from dev.backprop_lib.register import Budget, Gap, Outcome
from diagnostics.probe_lib import landing_verdicts

WINDOW_DAYS = 7
# Distinct PRs in WINDOW_DAYS that end on one failing verdict before it is a gap.
PR_BUDGET = 3
# Verdicts that are not a failure of the pipeline: a landing that deployed, had nothing to
# deploy, or waits on a host that applies it later; and the two that describe the PR itself,
# its conflict with master or its own red CI.
NOT_FAILURES = frozenset(
    {
        outcome.Verdict.SETTLED,
        outcome.Verdict.NOTHING_TO_DEPLOY,
        outcome.Verdict.DEFERRED,
        outcome.Verdict.MERGE_CONFLICT,
        outcome.Verdict.PR_CI_RED,
    }
)
TITLE_SUFFIX = " ends landings across PRs past its weekly budget"
WHAT = "landing verdict(s) over their weekly PR budget, last 7d"
SCOPE = "land.sh"
# rc 75 is a refusal to start a second landing for a PR whose landing is live.
_LANDING_LIVE_RC = 75
_VERDICT = re.compile(r"^VERDICT: (\S+)")
OUTCOME_PATH = "scripts/deploy_tools/land_lib/outcome.py"


class Unreadable(Exception):
    """A landing host's verdict log could not be read, so the counts would be partial."""


def verdict_cite(verdict: str, text: str) -> str | None:
    """The `path:line` of `verdict`'s member in `outcome.py`'s text, or None. Pure."""
    m = re.search(rf'^\s+\w+ = "{re.escape(verdict)}"$', text, re.MULTILINE)
    return f"{OUTCOME_PATH}:{text.count(chr(10), 0, m.start()) + 1}" if m else None


def find_gaps(rows: list[dict], now: float, outcome_text: str = "") -> list[Gap]:
    """The failing verdicts that ended at least PR_BUDGET distinct PRs in the window. Pure.

    Args:
        rows: each PR's newest record, as `landing_verdicts.gather` returns them.
        now: epoch seconds the window ends.
        outcome_text: `outcome.py`'s source, for the citation.
    """
    by_verdict: dict[str, list[dict]] = {}
    for row in rows:
        m = _VERDICT.match(str(row.get("line", "")))
        if not m or row.get("rc") == _LANDING_LIVE_RC:
            continue
        if now - float(row["at"]) > WINDOW_DAYS * 86400 or m.group(1) in NOT_FAILURES:
            continue
        by_verdict.setdefault(m.group(1), []).append(row)
    gaps = []
    for verdict, hits in by_verdict.items():
        if len(hits) < PR_BUDGET:
            continue
        hits.sort(key=lambda r: float(r["at"]), reverse=True)
        cite = verdict_cite(verdict, outcome_text)
        gaps.append(
            Gap(
                name=f"landing-{verdict}",
                scope=SCOPE,
                suffix=TITLE_SUFFIX,
                starts=tuple(float(r["at"]) for r in hits),
                budget=PR_BUDGET,
                severity="medium",
                detail=_detail(verdict, hits, now, cite),
                cite=cite,
                verify=f"`backprop.py landings` no longer lists landing-{verdict}",
                domain="cicd",
            )
        )
    gaps.sort(key=lambda g: (-g.count, g.name))
    return gaps


def _detail(verdict: str, hits: list[dict], now: float, cite: str | None) -> str:
    until = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d %H:%M")
    rows = [
        f"- #{r['pr']} on {r.get('host', '?')}, "
        f"{datetime.fromtimestamp(float(r['at']), UTC).strftime('%m-%d %H:%M')}: "
        f"`{str(r['line'])[:160]}`"
        for r in hits[:15]
    ]
    return "\n".join(
        [
            f"{len(hits)} PRs ended their landing on `VERDICT: {verdict}` in the "
            f"{WINDOW_DAYS} days to {until} UTC. Its budget is {PR_BUDGET} PRs. Each PR counts "
            "once, by its newest landing, so a PR that later settled is not counted.",
            "",
            *rows,
            "",
            f"The verdict is declared at `{cite}`." if cite else "",
            "",
            "To list them, run `uv run python scripts/diagnostics/probe.py landing-verdicts "
            "--all`. The verdict line carries no cause, so read each PR's landing log to "
            "tell which cause recurs.",
        ]
    )


def run(budget: Budget, now: float) -> Outcome:
    """Settle the window's recurring landing verdicts."""
    rows, unread = landing_verdicts.gather(socket.gethostname().split(".")[0])
    if unread:
        raise Unreadable(f"landing verdicts unread on {', '.join(unread)}")
    text = (register.REPO / OUTCOME_PATH).read_text()
    return register.settle("landings", find_gaps(rows, now, text), budget)
