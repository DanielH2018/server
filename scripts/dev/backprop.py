"""Turn production signal that misses its target into findings in the register.

`backprop.py alerts` reads the last week of Prometheus' `ALERTS`, collapsed to episodes by
`probe.py alerts`' own code, and finds each alert that fired and cleared more often than its
weekly episode budget. It attributes the gap to the rule file that declares the alert, looks
the alert up in the register, and decides one action per gap: open a finding, touch the open
one, file a regression of a fix that did not hold, or skip one the operator already ruled on.
It then measures each fixed finding it filed once a whole window has passed since the fix,
and comments once on each whose alert stayed under budget.

A dry run is the default and prints the decisions. `--file-findings` carries them out through
`findings.py`, at most `--limit` writes per run.

Typical usage example:

    uv run python scripts/dev/backprop.py alerts
    uv run python scripts/dev/backprop.py alerts --file-findings
"""

import argparse
import json
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from diagnostics.probe_lib import alerts as alert_history
from diagnostics.probe_lib import core
from lib import cli_help
from lib.exit_codes import PROBE_UNREADABLE
from lib.git import git
from lib.progress import count_line

REPO = Path(__file__).resolve().parents[2]
FINDINGS = REPO / "scripts" / "dev" / "findings.py"
WINDOW_DAYS = 7
# Cleared episodes in WINDOW_DAYS that make an alert a gap; an unlisted severity uses warning's.
EPISODE_BUDGET = {"critical": 2, "warning": 5}
FINDING_SEVERITY = {"critical": "medium", "warning": "low"}
# Alerts from these services are filed to the security domain and reserved for the operator.
SECURITY_SERVICES = frozenset({"authelia", "crowdsec"})
# Each history lookup is a GitHub search, which allows 30 a minute.
MAX_LOOKUPS = 10
SOURCE = "backprop"
TITLE_SUFFIX = " fires and clears past its weekly episode budget"
# The first line of the comment that confirms a fix held; a run posts it once per finding.
HELD_MARKER = "Held, measured by backprop.py:"
_RULED = frozenset({"not planned", "accepted", "refuted"})
_OWN_TITLE = re.compile(rf"^(\S+) \(([^)]+)\){re.escape(TITLE_SUFFIX)}$")
_RULE_SUFFIXES = (".yaml", ".yml", ".j2")


@dataclass(frozen=True)
class Gap:
    """One alert that cleared more often than its budget in the window.

    Attributes:
        alertname: the rule's `alert:` name.
        service: the alert's `service` label.
        severity: the alert's `severity` label.
        starts: epoch seconds each cleared episode began, newest first.
        budget: the episode budget the count was compared with.
        firing_s: total seconds the cleared episodes were firing.
    """

    alertname: str
    service: str
    severity: str
    starts: tuple[float, ...]
    budget: int
    firing_s: float

    @property
    def episodes(self) -> int:
        return len(self.starts)

    @property
    def title(self) -> str:
        return f"{self.alertname} ({self.service}){TITLE_SUFFIX}"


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


@dataclass(frozen=True)
class Held:
    """A fixed finding this tool filed whose alert stayed under budget for a full window after the fix.

    Attributes:
        issue: the closed finding.
        alertname: the alert its title names.
        service: the service its title names.
        episodes: cleared episodes since the day after the close.
        budget: the episode budget they were compared with.
    """

    issue: Issue
    alertname: str
    service: str
    episodes: int
    budget: int


@dataclass
class Run:
    """The decisions of one run, and the writes it carried out."""

    gaps: list[Gap]
    actions: list[Action] = field(default_factory=list)
    unlooked: list[Gap] = field(default_factory=list)
    held: list[Held] = field(default_factory=list)
    done: list[str] = field(default_factory=list)


def _firing_now(eps: list[dict], now: float, step_s: int) -> bool:
    return any(now - e["last_s"] <= step_s * alert_history._GAP_STEPS for e in eps)


def _severity_budget(eps: list[dict]) -> tuple[str, int]:
    """The alert's severity, critical if any episode was, and the budget it sets."""
    severity = max(
        (e["severity"] for e in eps), key=lambda s: s == "critical", default="warning"
    )
    return severity, EPISODE_BUDGET.get(severity, EPISODE_BUDGET["warning"])


def find_gaps(episodes: list[dict], now: float, step_s: int) -> list[Gap]:
    """The alerts whose cleared episodes exceed their budget, worst ratio first. Pure.

    A one-step episode is a blip and is not counted. An alert firing now is left out whole,
    because a live incident is the triage poller's and the pager's, not a recurrence. Shadow
    alerts page nobody and are left out.

    Args:
        episodes: `alert_episodes` output for the window.
        now: epoch seconds the window ends.
        step_s: the query step, which sets what counts as firing now.
    """
    gaps = []
    for (alertname, service), eps in _by_alert(episodes).items():
        if _firing_now(eps, now, step_s):
            continue
        cleared = [e for e in eps if e["last_s"] > e["first_s"]]
        severity, budget = _severity_budget(eps)
        if len(cleared) < budget:
            continue
        starts = tuple(sorted((e["first_s"] for e in cleared), reverse=True))
        firing = sum(e["last_s"] - e["first_s"] for e in cleared)
        gaps.append(Gap(alertname, service, severity, starts, budget, firing))
    gaps.sort(key=lambda g: (-g.episodes / g.budget, g.alertname, g.service))
    return gaps


def _by_alert(episodes: list[dict]) -> dict[tuple[str, str], list[dict]]:
    """The non-shadow episodes grouped by (alertname, service)."""
    grouped: dict[tuple[str, str], list[dict]] = {}
    for e in episodes:
        if not e["shadow"]:
            grouped.setdefault((e["alertname"], e["service"]), []).append(e)
    return grouped


def fixes_to_confirm(
    issues: list[Issue], episodes: list[dict], now: float, step_s: int
) -> list[Held]:
    """The fixed findings this tool filed whose alert stayed under budget since the fix. Pure.

    A finding is judged only once a whole window has passed since the day after it closed, so
    every episode in the window postdates the fix: a quiet first day proves nothing. An alert
    firing now is not confirmed. A finding whose title is not this tool's is left out.
    """
    grouped = _by_alert(episodes)
    held = []
    for issue in issues:
        title = _OWN_TITLE.match(issue.title)
        since = issue.fixed_from_s()
        if issue.outcome != "fixed" or not title or since is None:
            continue
        if now - since < WINDOW_DAYS * 86400:
            continue
        alertname, service = title.groups()
        eps = grouped.get((alertname, service), [])
        if _firing_now(eps, now, step_s):
            continue
        _, budget = _severity_budget(eps)
        cleared = sum(
            1 for e in eps if e["last_s"] > e["first_s"] and e["first_s"] >= since
        )
        if cleared < budget:
            held.append(Held(issue, alertname, service, cleared, budget))
    return held


def held_comment(h: Held, now: float) -> str:
    """The comment that records a fix held, opening with HELD_MARKER. Pure."""
    until = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d %H:%M")
    return (
        f"{HELD_MARKER} `{h.alertname}` (`service={h.service}`) cleared {h.episodes} times "
        f"in the {WINDOW_DAYS} days to {until} UTC, all after this finding closed on "
        f"{h.issue.closed}. Its budget is {h.budget}, so the fix held."
    )


def rule_source(alertname: str, texts: dict[str, str]) -> str | None:
    """The `path:line` that declares `alert: <alertname>`, preferring a hand-written file. Pure.

    A file whose first line starts `# GENERATED` is a fallback only: the fix belongs in the
    table it was generated from. `texts` maps repo-relative paths to their contents.
    """
    pattern = re.compile(
        rf"^[ \t]*-?[ \t]*alert:[ \t]*{re.escape(alertname)}[ \t]*$", re.MULTILINE
    )
    generated = None
    for path in sorted(texts):
        text = texts[path]
        m = pattern.search(text)
        if not m:
            continue
        cite = f"{path}:{text.count(chr(10), 0, m.start()) + 1}"
        if not text.startswith("# GENERATED"):
            return cite
        generated = generated or cite
    return generated


def names_alert(title: str, gap: Gap) -> bool:
    """Whether a finding's title is about this alert, and not the same alert on another service."""
    if not re.search(rf"\b{re.escape(gap.alertname)}\b", title):
        return False
    other = re.search(rf"\b{re.escape(gap.alertname)} \(([^)]+)\)", title)
    return other is None or other.group(1) == gap.service


def leads_with_alert(title: str, gap: Gap) -> bool:
    """Whether a finding's title has this alert as its subject: the title opens with its name."""
    return re.match(
        rf"`?{re.escape(gap.alertname)}\b", title
    ) is not None and names_alert(title, gap)


def rules_on(title: str, gap: Gap) -> bool:
    """Whether a ruling's title covers this alert: it names the alert or the alert's service.

    `issues` are register search hits, which match the body too, so a ruling such as "daniel-pi
    runs saturated" that names `PiLoadHigh` only in its body still reaches here.
    """
    return (
        names_alert(title, gap)
        or re.search(rf"\b{re.escape(gap.service)}\b", title) is not None
    )


def decide(gap: Gap, issues: list[Issue]) -> Action:
    """The action for one gap, given the register's search hits for its alert name. Pure.

    An open finding whose title names the alert is touched. A finding the operator closed as
    not planned, accepted or refuted silences the alert when its title names the alert or its
    service, because the search found the alert in it. Otherwise the newest finding closed as
    fixed whose title leads with the alert is judged by the episodes that began from the day
    after it closed: at or over budget is a regression, under is a fix that held. A fixed
    finding that only mentions the alert is no evidence about it. With none of these, a new
    finding is opened.
    """
    open_ = [i for i in issues if i.outcome == "open" and names_alert(i.title, gap)]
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
        and leads_with_alert(i.title, gap)
    ]
    if fixed:
        issue = max(fixed, key=lambda i: i.fixed_from_s() or 0)
        since = sum(1 for s in gap.starts if s >= (issue.fixed_from_s() or 0))
        if since >= gap.budget:
            return Action("regression", gap, issue, f"{since} episodes since it closed")
        return Action("held", gap, issue, f"{since} episodes since it closed")
    return Action("open", gap)


def finding_body(action: Action, cite: str | None, now: float) -> str:
    """The Markdown body `findings.py open` files for an `open` or `regression` action. Pure."""
    g = action.gap
    shown = ", ".join(
        datetime.fromtimestamp(s, UTC).strftime("%m-%d %H:%M") for s in g.starts[:10]
    )
    more = f" and {g.episodes - 10} more" if g.episodes > 10 else ""
    until = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d %H:%M")
    lines = [
        f"`{g.alertname}` (`service={g.service}`, `severity={g.severity}`) fired and cleared "
        f"{g.episodes} times in the {WINDOW_DAYS} days to {until} UTC. Its budget is "
        f"{g.budget}. The episodes fired for {g.firing_s / 3600:.1f}h in all.",
        "",
        f"Episode starts (UTC): {shown}{more}.",
        "",
        f"The rule is declared at `{cite}`."
        if cite
        else "No tracked rule file declares it.",
    ]
    if action.kind == "regression" and action.issue:
        lines += [
            "",
            f"#{action.issue.number} names this alert and was closed as fixed on "
            f"{action.issue.closed}. Counting from the next day, there were {action.reason}, "
            "at or over the budget. Either that fix did not stop this alert, or it addressed "
            "a different cause.",
        ]
    lines += [
        "",
        f"To list every episode, run `uv run python scripts/diagnostics/probe.py alerts "
        f"--days {WINDOW_DAYS} --check {g.alertname} --all`.",
        "",
        "Filed by `scripts/dev/backprop.py alerts`.",
    ]
    return "\n".join(lines)


def _findings(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(FINDINGS), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _history(term: str, limit: int = 20) -> list[Issue]:
    proc = _findings("history", term, "--json", "--limit", str(limit))
    if proc.returncode != 0:
        raise RuntimeError(f"findings.py history {term}: {proc.stderr.strip()[-300:]}")
    return [
        Issue(int(r["number"]), str(r["title"]), str(r["outcome"]), r.get("closed"))
        for r in json.loads(proc.stdout or "[]")
    ]


def _already_confirmed(number: int) -> bool:
    proc = _findings("show", str(number), "--json")
    if proc.returncode != 0:
        raise RuntimeError(f"findings.py show {number}: {proc.stderr.strip()[-300:]}")
    comments = json.loads(proc.stdout).get("comments") or []
    return any(str(c.get("body", "")).startswith(HELD_MARKER) for c in comments)


def _confirm(h: Held, now: float) -> str:
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as fh:
        fh.write(held_comment(h, now))
    proc = _findings("comment", str(h.issue.number), "--body-file", fh.name)
    Path(fh.name).unlink(missing_ok=True)
    name = f"{h.service}/{h.alertname}"
    if proc.returncode != 0:
        return f"{name}: held comment failed: {proc.stderr.strip()[-300:]}"
    return f"{name}: #{h.issue.number} commented held"


def _rule_texts() -> dict[str, str]:
    listed = git("ls-files", "k8s/roles", cwd=REPO).stdout.split()
    return {p: (REPO / p).read_text() for p in listed if p.endswith(_RULE_SUFFIXES)}


def _write(action: Action, cite: str | None, now: float) -> str:
    g = action.gap
    if action.kind == "touch" and action.issue:
        proc = _findings("touch", str(action.issue.number), "--source", SOURCE)
    else:
        security = g.service in SECURITY_SERVICES
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as fh:
            fh.write(finding_body(action, cite, now))
        args = [
            "open",
            "--title",
            g.title,
            "--body-file",
            fh.name,
            "--severity",
            FINDING_SEVERITY.get(g.severity, "low"),
            "--kind",
            "gap",
            "--domain",
            "security" if security else "backup-observability",
            "--source",
            SOURCE,
            "--verify-by",
            f"`backprop.py alerts` no longer lists {g.service}/{g.alertname}",
        ]
        if cite:
            args += ["--file", cite]
        if security:
            args.append("--manual")
        proc = _findings(*args)
        Path(fh.name).unlink(missing_ok=True)
    if proc.returncode != 0:
        return f"{g.service}/{g.alertname}: {action.kind} failed: {proc.stderr.strip()[-300:]}"
    return f"{g.service}/{g.alertname}: {(proc.stdout.strip().splitlines() or [action.kind])[-1]}"


def _report(run: Run) -> str:
    head = (
        f"{len(run.gaps)} alert(s) over their weekly episode budget, last {WINDOW_DAYS}d; "
        + (count_line(a.kind for a in run.actions) or "none looked up")
    )
    if run.unlooked:
        head += f"; {len(run.unlooked)} past the {MAX_LOOKUPS}-lookup cap"
    if run.held:
        head += f"; {len(run.held)} fix(es) held"
    rows = [
        f"{'fix held':<10} {h.service}/{h.alertname}  {h.episodes}/{h.budget} episodes "
        f"#{h.issue.number} (since it closed)"
        for h in run.held
    ]
    for a in run.actions:
        ref = f" #{a.issue.number}" if a.issue else ""
        why = f" ({a.reason})" if a.reason else ""
        rows.append(
            f"{a.kind:<10} {a.gap.service}/{a.gap.alertname}  "
            f"{a.gap.episodes}/{a.gap.budget} episodes{ref}{why}"
        )
    return "\n".join([head, "", *rows, *(["", *run.done] if run.done else [])])


def run_alerts(ns: argparse.Namespace, now: float | None = None) -> int:
    """Read the window's alert episodes, decide each gap's action, and carry out up to `limit`."""
    now = now if now is not None else datetime.now(UTC).timestamp()
    base, pin = core.prom_endpoint()
    try:
        data = core.fetch_parsed(
            alert_history.range_url(base, WINDOW_DAYS, now), resolve=pin
        )
    except core.Unreadable:
        return PROBE_UNREADABLE
    if data.get("status") != "success":
        print(f"ALERTS history unread: status {data.get('status')!r}", file=sys.stderr)
        return PROBE_UNREADABLE
    step_s = alert_history.step_seconds(WINDOW_DAYS)
    episodes = alert_history.alert_episodes(
        data.get("data", {}).get("result", []), step_s
    )
    run = Run(find_gaps(episodes, now, step_s))
    run.unlooked = run.gaps[MAX_LOOKUPS:]
    texts = _rule_texts()
    writes = 0
    for gap in run.gaps[:MAX_LOOKUPS]:
        action = decide(gap, _history(gap.alertname))
        run.actions.append(action)
        if ns.file_findings and action.kind in {"open", "touch", "regression"}:
            if writes < ns.limit:
                run.done.append(_write(action, rule_source(gap.alertname, texts), now))
                writes += 1
    candidates = fixes_to_confirm(_history(SOURCE, limit=50), episodes, now, step_s)
    for h in candidates[:MAX_LOOKUPS]:
        if _already_confirmed(h.issue.number):
            continue
        run.held.append(h)
        if ns.file_findings and writes < ns.limit:
            run.done.append(_confirm(h, now))
            writes += 1
    if ns.json:
        print(
            json.dumps(
                [
                    {
                        "kind": a.kind,
                        "alert": a.gap.alertname,
                        "service": a.gap.service,
                        "episodes": a.gap.episodes,
                        "budget": a.gap.budget,
                        "issue": a.issue.number if a.issue else None,
                        "rule": rule_source(a.gap.alertname, texts),
                    }
                    for a in run.actions
                ]
                + [
                    {
                        "kind": "fix held",
                        "alert": h.alertname,
                        "service": h.service,
                        "episodes": h.episodes,
                        "budget": h.budget,
                        "issue": h.issue.number,
                        "rule": rule_source(h.alertname, texts),
                    }
                    for h in run.held
                ]
            )
        )
    else:
        print(_report(run))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = cli_help.ArgumentParser(
        description="Turn production signal that misses its target into findings in the register."
    )
    sub = parser.add_subparsers(dest="signal", required=True)
    a = sub.add_parser(
        "alerts", help="alerts that fire and clear past their weekly budget"
    )
    a.add_argument(
        "--file-findings",
        action="store_true",
        help="carry out the decisions through findings.py; without it, a dry run",
    )
    a.add_argument(
        "--limit", type=int, default=3, help="the most findings writes in one run"
    )
    a.add_argument("--json", action="store_true", help="print the decisions as JSON")
    ns = parser.parse_args(argv)
    return run_alerts(ns)


if __name__ == "__main__":
    sys.exit(main())
