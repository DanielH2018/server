"""The alert signal: alerts that fire and clear past their weekly episode budget.

It reads 7 days of firing alerts, metric and log rules alike, through `probe.py alerts`' own
episode code, finds
each alert whose cleared episodes reached its budget, and cites the rule file that declares
it. It also measures each fixed finding it filed once a whole window has passed since the fix,
and comments once on each whose alert stayed under budget.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from dev.backprop_lib import register
from dev.backprop_lib.register import (
    Budget,
    Findings,
    Gap,
    HeldComment,
    Issue,
    Outcome,
)
from diagnostics.probe_lib import alerts as alert_history
from lib import observability
from diagnostics.probe_lib.alerts import Episode
from lib.git import git
from lib.json_types import as_object, as_object_list, object_or_empty

WINDOW_DAYS = 7
# Cleared episodes in WINDOW_DAYS that make an alert a gap; an unlisted severity uses warning's.
EPISODE_BUDGET = {"critical": 2, "warning": 5}
# Equals the warnings' `group_wait` in observability's alertmanager.yml.j2; a shorter warning posts nothing.
WARNING_POSTS_AFTER_S = 15 * 60
# An alert that is meant to fire and clear often on one service gets its own budget here, keyed
# (alertname, service), with the reason. One check of a general rule is `CheckFailed/<check>`.
# Closing an alert's finding as accepted silences it instead; an entry here raises its threshold.
BUDGET_OVERRIDES: dict[tuple[str, str], tuple[int, str]] = {}
FINDING_SEVERITY = {"critical": "medium", "warning": "low"}
# Alerts from these services are filed to the security domain and reserved for the operator.
SECURITY_SERVICES = frozenset({"authelia", "crowdsec"})
# Log rules on security events. The register is public, so their episodes are never filed; each
# one already posts when it fires.
UNFILED_ALERTS = frozenset(
    {
        "AutheliaRepeatedWrongCodes",
        "HostAccessRulesChanged",
        "HostLoginWithUnknownKey",
        "KubernetesCredentialTaken",
        "KubernetesPodSessionOpened",
        "KubernetesRbacChangedOutsideFlux",
        "LokiSecurityLogSilent",
        "NotesAccessAnswered",
    }
)
WHAT = "alert(s) over their weekly episode budget, last 7d"
_OWN_TITLE = re.compile(
    rf"^(\S+) \(([^)]+)\){re.escape(register.TITLE_SUFFIXES['alerts'])}$"
)
_RULE_SUFFIXES = (".yaml", ".yml", ".j2")


class Unreadable(Exception):
    """The alert history could not be read from Prometheus."""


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


def _firing_now(eps: Sequence[Episode], now: float, step_s: int) -> bool:
    return any(now - e["last_s"] <= step_s * alert_history._GAP_STEPS for e in eps)


def _counts(e: Episode) -> bool:
    """Whether an episode is more than a blip, and lasted long enough to post if it is a warning."""
    lasted = e["last_s"] - e["first_s"]
    return lasted > 0 and (
        e["severity"] == "critical" or lasted >= WARNING_POSTS_AFTER_S
    )


def _severity_budget(
    alertname: str, service: str, eps: Sequence[Episode]
) -> tuple[str, int]:
    """The alert's severity, critical if any episode was, and its budget: its override, else the severity's."""
    severity = max(
        (e["severity"] for e in eps), key=lambda s: s == "critical", default="warning"
    )
    if (alertname, service) in BUDGET_OVERRIDES:
        return severity, BUDGET_OVERRIDES[alertname, service][0]
    return severity, EPISODE_BUDGET.get(severity, EPISODE_BUDGET["warning"])


def _by_alert(episodes: Sequence[Episode]) -> dict[tuple[str, str], list[Episode]]:
    """The non-shadow episodes grouped by (alertname, service)."""
    grouped: dict[tuple[str, str], list[Episode]] = {}
    for e in episodes:
        if not e["shadow"]:
            grouped.setdefault((e["alertname"], e["service"]), []).append(e)
    return grouped


def rule_source(alertname: str, texts: dict[str, str]) -> str | None:
    """The `path:line` that declares `alert: <alertname>`, from the first file by path. Pure.

    `texts` maps repo-relative paths to their contents. The check in `CheckFailed/<check>` names no
    rule, so it is dropped.
    """
    alertname, _, _ = alertname.partition("/")
    pattern = re.compile(
        rf"^[ \t]*-?[ \t]*alert:[ \t]*{re.escape(alertname)}[ \t]*$", re.MULTILINE
    )
    for path in sorted(texts):
        text = texts[path]
        m = pattern.search(text)
        if m:
            return f"{path}:{text.count(chr(10), 0, m.start()) + 1}"
    return None


def _detail(
    alertname: str,
    service: str,
    severity: str,
    cleared: Sequence[Episode],
    budget: int,
    cite: str | None,
    now: float,
) -> str:
    starts = sorted((e["first_s"] for e in cleared), reverse=True)
    shown = ", ".join(
        datetime.fromtimestamp(s, UTC).strftime("%m-%d %H:%M") for s in starts[:10]
    )
    more = f" and {len(starts) - 10} more" if len(starts) > 10 else ""
    until = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d %H:%M")
    firing_h = sum(e["last_s"] - e["first_s"] for e in cleared) / 3600
    return "\n".join(
        [
            f"`{alertname}` (`service={service}`, `severity={severity}`) fired and cleared "
            f"{len(cleared)} times in the {WINDOW_DAYS} days to {until} UTC. Its budget is "
            f"{budget}. The episodes fired for {firing_h:.1f}h in all.",
            "",
            f"Episode starts (UTC): {shown}{more}.",
            "",
            f"The rule is declared at `{cite}`."
            if cite
            else "No tracked rule file declares it.",
            "",
            f"To list every episode, run `uv run python scripts/diagnostics/probe.py alerts "
            f"--days {WINDOW_DAYS} --check {alertname} --all`.",
        ]
    )


def find_gaps(
    episodes: Sequence[Episode],
    now: float,
    step_s: int,
    texts: dict[str, str] | None = None,
) -> list[Gap]:
    """The alerts whose cleared episodes reached their budget, criticals first and then by ratio. Pure.

    `_counts` says which episodes count. An alert firing now is left out whole,
    because a live incident is the triage poller's and the pager's, not a recurrence. Shadow
    alerts page nobody and are left out, and so are `UNFILED_ALERTS`.

    Args:
        episodes: `alert_episodes` output for the window.
        now: epoch seconds the window ends.
        step_s: the query step, which sets what counts as firing now.
        texts: the tracked rule files by path, for the citation; None cites nothing.
    """
    gaps = []
    for (alertname, service), eps in _by_alert(episodes).items():
        if alertname in UNFILED_ALERTS or _firing_now(eps, now, step_s):
            continue
        cleared = [e for e in eps if _counts(e)]
        severity, budget = _severity_budget(alertname, service, eps)
        if len(cleared) < budget:
            continue
        cite = rule_source(alertname, texts or {})
        security = service in SECURITY_SERVICES
        gaps.append(
            Gap(
                name=alertname,
                scope=service,
                suffix=register.TITLE_SUFFIXES["alerts"],
                starts=tuple(sorted((e["first_s"] for e in cleared), reverse=True)),
                budget=budget,
                severity=FINDING_SEVERITY.get(severity, "low"),
                detail=_detail(
                    alertname, service, severity, cleared, budget, cite, now
                ),
                cite=cite,
                verify=f"`backprop.py alerts` no longer lists {service}/{alertname}",
                domain="security" if security else "backup-observability",
                reserve=security,
            )
        )
    critical = FINDING_SEVERITY["critical"]
    gaps.sort(
        key=lambda g: (g.severity != critical, -g.count / g.budget, g.name, g.scope)
    )
    return gaps


def fixes_to_confirm(
    issues: list[Issue], episodes: Sequence[Episode], now: float, step_s: int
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
        _, budget = _severity_budget(alertname, service, eps)
        cleared = sum(1 for e in eps if _counts(e) and e["first_s"] >= since)
        if cleared < budget:
            held.append(Held(issue, alertname, service, cleared, budget))
    return held


def held_comment(h: Held, now: float) -> str:
    """The comment that records a fix held, opening with HELD_MARKER. Pure."""
    until = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d %H:%M")
    return (
        f"{register.HELD_MARKER} `{h.alertname}` (`service={h.service}`) cleared "
        f"{h.episodes} times in the {WINDOW_DAYS} days to {until} UTC, all after this finding "
        f"closed on {h.issue.closed}. Its budget is {h.budget}, so the fix held."
    )


def read_episodes(now: float) -> tuple[list[Episode], int]:
    """The window's alert episodes from Prometheus, and the query step they were read at."""
    base, pin = observability.prom_endpoint()
    try:
        data = as_object(
            observability.CLIENT.parsed(
                alert_history.range_url(base, WINDOW_DAYS, now), resolve=pin
            ),
            "ALERTS response",
        )
    except observability.Unreadable as e:
        raise Unreadable("ALERTS history unread") from e
    if data.get("status") != "success":
        raise Unreadable(f"ALERTS history unread: status {data.get('status')!r}")
    step_s = alert_history.step_seconds(WINDOW_DAYS)
    return alert_history.alert_episodes(
        as_object_list(
            object_or_empty(data.get("data")).get("result"), "ALERTS result"
        ),
        step_s,
    ), step_s


def rule_texts() -> dict[str, str]:
    listed = git("ls-files", "k8s/roles", cwd=register.REPO).stdout.split()
    return {
        p: (register.REPO / p).read_text() for p in listed if p.endswith(_RULE_SUFFIXES)
    }


def run(budget: Budget, now: float) -> Outcome:
    """Settle the window's alert gaps, and confirm the fixes that held."""
    episodes, step_s = read_episodes(now)
    return settle_episodes(episodes, step_s, budget, now)


def settle_episodes(
    episodes: list[Episode],
    step_s: int,
    budget: Budget,
    now: float,
    findings: Findings = register.run_findings,
) -> Outcome:
    """Decide the gaps and the held fixes in `episodes`, then make the writes the budget allows."""
    gaps = find_gaps(episodes, now, step_s, rule_texts())
    out = register.look_up("alerts", gaps, budget, findings)
    _add_held_fixes(out, episodes, step_s, budget, now, findings)
    register.carry_out(out, budget, findings)
    return out


def _add_held_fixes(
    out: Outcome,
    episodes: list[Episode],
    step_s: int,
    budget: Budget,
    now: float,
    findings: Findings,
) -> None:
    """Add a note and a pending comment to `out` for each held fix with no comment yet."""
    if not budget.take_lookup():
        return
    own = register.history(register.SOURCE, findings)
    if len(own) >= register.SEARCH_LIMIT:
        out.notes.append(
            f"the `{register.SOURCE}` search was cut off at {register.SEARCH_LIMIT} hits, "
            "so a fix that held may be missing"
        )
    for h in fixes_to_confirm(own, episodes, now, step_s):
        if not budget.take_lookup():
            break
        if register.has_comment_starting(
            h.issue.number, register.HELD_MARKER, findings
        ):
            continue
        out.notes.append(
            f"{'fix held':<10} {h.service}/{h.alertname}  {h.episodes}/{h.budget} "
            f"#{h.issue.number} (since it closed)"
        )
        label = f"{h.service}/{h.alertname}"
        out.comments.append(HeldComment(h.issue.number, held_comment(h, now), label))
