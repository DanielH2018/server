"""The findings register as `backprop.py` sees it: gaps, the decision table, and the writes.

A signal module turns production signal into `Gap`s. This module decides what the register
should do about each one and carries it out through `scripts/dev/findings.py`, within one
`Budget` of lookups and writes that every signal in a run shares.
"""

import json
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from lib.progress import count_line

REPO = Path(__file__).resolve().parents[3]
FINDINGS = REPO / "scripts" / "dev" / "findings.py"
SOURCE = "backprop"
# The first line of the comment that confirms a fix held; a run posts it once per finding.
HELD_MARKER = "Held, measured by backprop.py:"
# Every lookup is a GitHub search or issue read, and search allows 30 a minute.
MAX_LOOKUPS = 24
# The gaps one signal may look up, so the first signal in a run cannot spend every lookup.
SIGNAL_LOOKUPS = 10
_RULED = frozenset({"not planned", "accepted", "refuted"})
# Each signal's title suffix, keyed by the signal's CLI name. A title is `<name> (<scope>)<suffix>`.
TITLE_SUFFIXES = {
    "alerts": " fires and clears past its weekly episode budget",
    "autofix": " drives autofix-bridge blocklisting past its weekly budget",
    "hooks": " hooks report errors past their weekly budget",
    "landings": " ends landings across PRs past its weekly budget",
    "sweep": " fails the nightly sweep past its weekly budget",
    "triage": " keeps falling with no triage route",
}


@dataclass(frozen=True)
class Gap:
    """One subject whose occurrences in the window reached its budget.

    Attributes:
        name: what recurred, as the finding's title names it: an alert, a verdict, a test.
        scope: where it recurred: a service, a host, a test file.
        suffix: the rest of the title, after `<name> (<scope>)`. It carries no count, because
            `findings.py open` fingerprints the title.
        starts: epoch seconds of each occurrence, newest first.
        budget: the count that makes a gap.
        severity: the finding's severity: high, medium or low.
        detail: the finding body's Markdown, before the regression note and the footer.
        cite: the `path:line` the finding cites, or None.
        verify: the finding's verify-by prose.
        domain: the finding's domain.
        reserve: hold the finding for the operator alone (`operator-only`).
        repo: the register to file in, as OWNER/NAME, or None for this repo's.
    """

    name: str
    scope: str
    suffix: str
    starts: tuple[float, ...]
    budget: int
    severity: str
    detail: str
    cite: str | None = None
    verify: str = ""
    domain: str = "backup-observability"
    reserve: bool = False
    repo: str | None = None

    @property
    def count(self) -> int:
        return len(self.starts)

    @property
    def title(self) -> str:
        return f"{self.name} ({self.scope}){self.suffix}"


@dataclass(frozen=True)
class Issue:
    """One register entry that `findings.py history --json` returned."""

    number: int
    title: str
    outcome: str
    closed: str | None

    def fixed_from_s(self) -> float | None:
        """The start of the day after the close: the close date has no time, and the fix deploys after it."""
        if not self.closed:
            return None
        day = datetime.strptime(self.closed, "%Y-%m-%d").replace(tzinfo=UTC).timestamp()
        return day + 86400


@dataclass(frozen=True)
class Action:
    """What to do about one gap: `open`, `touch`, `regression`, `held` or `skip`."""

    kind: str
    gap: Gap
    issue: Issue | None = None
    reason: str = ""


def names_subject(title: str, gap: Gap) -> bool:
    """Whether a finding's title names this gap's subject, and not the same one in another scope."""
    if not re.search(rf"\b{re.escape(gap.name)}\b", title):
        return False
    other = re.search(rf"\b{re.escape(gap.name)} \(([^)]+)\)", title)
    return other is None or other.group(1) == gap.scope


def leads_with_subject(title: str, gap: Gap) -> bool:
    """Whether a finding's title has this gap's subject as its own: the title opens with its name."""
    opens = re.match(rf"`?{re.escape(gap.name)}\b", title) is not None
    return opens and names_subject(title, gap)


def rules_on(title: str, gap: Gap) -> bool:
    """Whether a ruling's title covers this gap: it names the subject or the subject's scope.

    `issues` are register search hits, which match the body too, so a ruling such as "daniel-pi
    runs saturated" that names `PiLoadHigh` only in its body still reaches here.
    """
    if names_subject(title, gap):
        return True
    return re.search(rf"\b{re.escape(gap.scope)}\b", title) is not None


def another_signals(title: str, gap: Gap) -> bool:
    """Whether a finding's title is another signal's title for this gap's subject."""
    subject = f"{gap.name} ({gap.scope})"
    return any(
        title == subject + suffix
        for suffix in TITLE_SUFFIXES.values()
        if suffix != gap.suffix
    )


def decide(gap: Gap, issues: list[Issue]) -> Action:
    """The action for one gap, given the register's search hits for its subject's name. Pure.

    A finding another signal filed for the same subject is set aside first, so each signal keeps
    its own finding, body and verify-by. Of the rest, an open finding whose title names the subject is touched. A finding the operator closed as
    not planned, accepted or refuted silences the gap when its title names the subject or its
    scope, because the search found the subject in it. Otherwise the newest finding closed as
    fixed whose title leads with the subject is judged by the occurrences from the day after it
    closed: at or over budget is a regression, under is a fix that held. A fixed finding that
    only mentions the subject is no evidence about it. With none of these, a new finding is
    opened.
    """
    issues = [i for i in issues if not another_signals(i.title, gap)]
    open_ = [i for i in issues if i.outcome == "open" and names_subject(i.title, gap)]
    if open_:
        return Action("touch", gap, max(open_, key=lambda i: i.number))
    ruled = [i for i in issues if i.outcome in _RULED and rules_on(i.title, gap)]
    if ruled:
        issue = max(ruled, key=lambda i: i.number)
        return Action("skip", gap, issue, f"closed {issue.outcome}")
    fixed = [
        i
        for i in issues
        if i.outcome == "fixed"
        and i.fixed_from_s() is not None
        and leads_with_subject(i.title, gap)
    ]
    if fixed:
        issue = max(fixed, key=lambda i: i.fixed_from_s() or 0)
        since = sum(1 for s in gap.starts if s >= (issue.fixed_from_s() or 0))
        if since >= gap.budget:
            return Action("regression", gap, issue, f"{since} since it closed")
        return Action("held", gap, issue, f"{since} since it closed")
    return Action("open", gap)


def finding_body(action: Action) -> str:
    """The Markdown body `findings.py` files for an action, or refreshes on a `touch`. Pure."""
    lines = [action.gap.detail]
    if action.kind == "regression" and action.issue:
        lines += [
            "",
            f"#{action.issue.number} names this subject and was closed as fixed on "
            f"{action.issue.closed}. Counting from the next day, there were "
            f"{action.reason}, at or over the budget. Either that fix did not stop it, or it "
            "addressed a different cause.",
        ]
    lines += ["", "Filed by `scripts/dev/backprop.py`."]
    return "\n".join(lines)


def _findings(*args: str, repo: str | None = None) -> subprocess.CompletedProcess:
    target = ["--repo", repo] if repo else []
    return subprocess.run(
        [sys.executable, str(FINDINGS), *args, *target],
        capture_output=True,
        text=True,
        check=False,
    )


class Unread(Exception):
    """A register read failed, so the run cannot decide what it would have decided."""


@dataclass
class Budget:
    """The lookups and writes one run may still spend, shared by every signal in it.

    Attributes:
        writes: the register writes left.
        lookups: the register reads left.
        file: whether writes are carried out; False is a dry run.
    """

    writes: int
    file: bool
    lookups: int = MAX_LOOKUPS

    def take_lookup(self) -> bool:
        if self.lookups <= 0:
            return False
        self.lookups -= 1
        return True


def history(term: str, repo: str | None = None, limit: int = 20) -> list[Issue]:
    """The register's search hits for `term`. The caller spends a lookup for it."""
    proc = _findings("history", term, "--json", "--limit", str(limit), repo=repo)
    if proc.returncode != 0:
        raise Unread(f"findings.py history {term}: {proc.stderr.strip()[-300:]}")
    return [
        Issue(int(r["number"]), str(r["title"]), str(r["outcome"]), r.get("closed"))
        for r in json.loads(proc.stdout or "[]")
    ]


def has_comment_starting(number: int, marker: str) -> bool:
    """Whether finding `number` carries a comment that opens with `marker`."""
    proc = _findings("show", str(number), "--json")
    if proc.returncode != 0:
        raise Unread(f"findings.py show {number}: {proc.stderr.strip()[-300:]}")
    comments = json.loads(proc.stdout).get("comments") or []
    return any(str(c.get("body", "")).startswith(marker) for c in comments)


def _body_file(text: str) -> str:
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as fh:
        fh.write(text)
    return fh.name


def write(
    action: Action, findings: Callable[..., subprocess.CompletedProcess] = _findings
) -> str:
    """Carry out one `open`, `touch` or `regression` action; return one line naming the result.

    `findings` runs `findings.py` with the given arguments; a test passes a fake.
    """
    g = action.gap
    label = f"{g.scope}/{g.name}"
    body = _body_file(finding_body(action))
    if action.kind == "touch" and action.issue:
        proc = findings(
            "touch",
            str(action.issue.number),
            "--source",
            SOURCE,
            "--body-file",
            body,
            repo=g.repo,
        )
    else:
        args = [
            "open",
            "--title",
            g.title,
            "--body-file",
            body,
            "--severity",
            g.severity,
            "--kind",
            "gap",
            "--domain",
            g.domain,
            "--source",
            SOURCE,
            "--verify-by",
            g.verify,
        ]
        if g.cite:
            args += ["--file", g.cite]
        if g.reserve:
            args.append("--reserve")
        proc = findings(*args, repo=g.repo)
    Path(body).unlink(missing_ok=True)
    if proc.returncode != 0:
        return f"{label}: {action.kind} failed: {proc.stderr.strip()[-300:]}"
    return f"{label}: {(proc.stdout.strip().splitlines() or [action.kind])[-1]}"


def comment(number: int, text: str, label: str) -> str:
    """Post `text` as a plain comment on finding `number`; return one line naming the result."""
    body = _body_file(text)
    proc = _findings("comment", str(number), "--body-file", body)
    Path(body).unlink(missing_ok=True)
    if proc.returncode != 0:
        return f"{label}: comment failed: {proc.stderr.strip()[-300:]}"
    return f"{label}: #{number} commented"


@dataclass
class Outcome:
    """One signal's decisions in a run, and the writes it carried out.

    Attributes:
        signal: the signal's name, as the CLI spells it.
        gaps: every gap the signal found, worst first.
        actions: the decision for each gap that was looked up.
        unlooked: the gaps the shared lookup budget did not reach.
        notes: extra rows the signal reports, such as a fix that held.
        done: one line per write carried out.
    """

    signal: str
    gaps: list[Gap]
    actions: list[Action] = field(default_factory=list)
    unlooked: list[Gap] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    done: list[str] = field(default_factory=list)


def settle(signal: str, gaps: list[Gap], budget: Budget) -> Outcome:
    """Decide each gap against the register and carry out the writes the budget allows."""
    out = Outcome(signal, gaps)
    for i, gap in enumerate(gaps):
        if i >= SIGNAL_LOOKUPS or not budget.take_lookup():
            out.unlooked = gaps[i:]
            break
        action = decide(gap, history(gap.name, repo=gap.repo))
        out.actions.append(action)
        if (
            action.kind in {"open", "touch", "regression"}
            and budget.file
            and budget.writes > 0
        ):
            out.done.append(write(action))
            budget.writes -= 1
    return out


def report(out: Outcome, what: str) -> str:
    """The count line for one signal, then one row per decided gap and per write. Pure.

    `what` names the gaps in the count line, such as "alert(s) over their weekly episode budget".
    """
    head = f"{out.signal}: {len(out.gaps)} {what}; " + (
        count_line(a.kind for a in out.actions) or "none looked up"
    )
    if out.unlooked:
        head += f"; {len(out.unlooked)} past the lookup budget"
    rows = [*out.notes]
    for a in out.actions:
        ref = f" #{a.issue.number}" if a.issue else ""
        why = f" ({a.reason})" if a.reason else ""
        rows.append(
            f"{a.kind:<10} {a.gap.scope}/{a.gap.name}  {a.gap.count}/{a.gap.budget}{ref}{why}"
        )
    return "\n".join([head, *rows, *out.done])


def as_json(out: Outcome) -> list[dict]:
    """One compact record per decided gap, for `--json`. Pure."""
    return [
        {
            "signal": out.signal,
            "kind": a.kind,
            "name": a.gap.name,
            "scope": a.gap.scope,
            "count": a.gap.count,
            "budget": a.gap.budget,
            "issue": a.issue.number if a.issue else None,
            "cite": a.gap.cite,
        }
        for a in out.actions
    ]
