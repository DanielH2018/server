"""Turn production signal that misses its target into findings in the register.

`backprop.py alerts` reads the last week of Prometheus' `ALERTS`, collapsed to episodes by
`probe.py alerts`' own code, and finds each alert that fired and cleared more often than its
weekly episode budget. It attributes the gap to the rule file that declares the alert, looks
the alert up in the register, and decides one action per gap: open a finding, touch the open
one, file a regression of a fix that did not hold, or skip one the operator already ruled on.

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
_RULED = frozenset({"not planned", "accepted", "refuted"})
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
        return f"{self.alertname} ({self.service}) fires and clears past its weekly episode budget"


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


@dataclass
class Run:
    """The decisions of one run, and the writes it carried out."""

    gaps: list[Gap]
    actions: list[Action] = field(default_factory=list)
    unlooked: list[Gap] = field(default_factory=list)
    done: list[str] = field(default_factory=list)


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
    live_gap = step_s * alert_history._GAP_STEPS
    grouped: dict[tuple[str, str], list[dict]] = {}
    for e in episodes:
        if e["shadow"]:
            continue
        grouped.setdefault((e["alertname"], e["service"]), []).append(e)
    gaps = []
    for (alertname, service), eps in grouped.items():
        if any(now - e["last_s"] <= live_gap for e in eps):
            continue
        cleared = [e for e in eps if e["last_s"] > e["first_s"]]
        severity = max((e["severity"] for e in eps), key=lambda s: s == "critical")
        budget = EPISODE_BUDGET.get(severity, EPISODE_BUDGET["warning"])
        if len(cleared) < budget:
            continue
        starts = tuple(sorted((e["first_s"] for e in cleared), reverse=True))
        firing = sum(e["last_s"] - e["first_s"] for e in cleared)
        gaps.append(Gap(alertname, service, severity, starts, budget, firing))
    gaps.sort(key=lambda g: (-g.episodes / g.budget, g.alertname, g.service))
    return gaps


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


def _history(alertname: str) -> list[Issue]:
    proc = _findings("history", alertname, "--json", "--limit", "20")
    if proc.returncode != 0:
        raise RuntimeError(
            f"findings.py history {alertname}: {proc.stderr.strip()[-300:]}"
        )
    return [
        Issue(int(r["number"]), str(r["title"]), str(r["outcome"]), r.get("closed"))
        for r in json.loads(proc.stdout or "[]")
    ]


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
    rows = []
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
