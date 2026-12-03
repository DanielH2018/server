"""The autofix signal: one reason that keeps making autofix-bridge blocklist releases.

autofix-bridge logs each action as `Blocklisted + re-searched [<App>] <release> — <reason>
(...)`. This signal counts those lines per reason in the homelab Loki with a LogQL metric
query, so no line limit cuts it short. A reason is normalised before it is counted: the text
after its first colon names one release, and digits name one episode, so both go. A reason
that drove at least ACTION_BUDGET actions in the window is a gap.

Each action is the bridge doing its job; a reason that recurs means the *arr stack keeps
grabbing a release it will have to throw away, so the fix is usually upstream of the bridge,
in a quality profile or a Sonarr setting. The finding cites the code that names the reason.
A window with no autofix-bridge line at all is unreadable, because the bridge logs every cycle.
"""

import re
from datetime import UTC, datetime

from dev.backprop_lib import register
from dev.backprop_lib.register import Budget, Gap, Outcome
from diagnostics.probe_lib import core
from diagnostics.probe_lib.obs_api import loki_query_url
from lib.json_types import as_list, as_object, as_object_list, object_or_empty

WINDOW_DAYS = 7
# Actions for one reason in WINDOW_DAYS before it is a gap.
ACTION_BUDGET = 10
SCOPE = "autofix-bridge"
TITLE_SUFFIX = " drives autofix-bridge blocklisting past its weekly budget"
WHAT = "autofix reason(s) over their weekly action budget, last 7d"
AUTOFIX = "k8s/roles/autofix-bridge/files/autofix.py"
_SELECTOR = '{container="autofix-bridge"}'
_ACTIONS = (
    f'sum by (reason) (count_over_time({_SELECTOR} |= "Blocklisted" '
    f'| regexp "— (?P<reason>.+?) \\\\(" [{WINDOW_DAYS}d]))'
)
_ANY = f"sum(count_over_time({_SELECTOR} [{WINDOW_DAYS}d]))"


class Unreadable(Exception):
    """The homelab Loki could not be read, or held no autofix-bridge line in the window."""


def normalise(reason: str) -> str:
    """The reason with its release-specific tail and its numbers removed. Pure."""
    head = reason.split(":", 1)[0]
    return re.sub(r"\s+", " ", re.sub(r"\d+", "N", head)).strip()


def find_gaps(counts: dict[str, int], now: float, cite: str | None) -> list[Gap]:
    """The normalised reasons that drove at least ACTION_BUDGET actions. Pure."""
    merged: dict[str, int] = {}
    for reason, n in counts.items():
        key = normalise(reason)
        merged[key] = merged.get(key, 0) + n
    until = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d %H:%M")
    gaps = []
    for reason, n in merged.items():
        if n < ACTION_BUDGET:
            continue
        detail = (
            f'autofix-bridge blocklisted and re-searched a release {n} times for "{reason}" '
            f"in the {WINDOW_DAYS} days to {until} UTC. Its budget is {ACTION_BUDGET}.\n\n"
            "Each action is the bridge working as designed. A reason that recurs means the "
            "*arr stack keeps grabbing a release it then has to throw away, so the fix is "
            "usually upstream: a quality or release profile, or a Sonarr or Radarr setting, "
            f"not the bridge. The reason is named in `{cite}`.\n\n"
            "To list the actions, run `uv run python scripts/diagnostics/probe.py loki-query "
            f"--since {WINDOW_DAYS}d --limit 500 '{_SELECTOR} |= \"Blocklisted\"'`."
        )
        gaps.append(
            Gap(
                name=reason,
                scope=SCOPE,
                suffix=TITLE_SUFFIX,
                starts=(now,) * n,
                budget=ACTION_BUDGET,
                severity="low",
                detail=detail,
                cite=cite,
                verify=f'`backprop.py autofix` no longer lists "{reason}"',
                domain="container",
            )
        )
    gaps.sort(key=lambda g: (-g.count, g.name))
    return gaps


def _metric(logql: str, now: float, label: str) -> dict[str, int]:
    """Each series' count at the end of the window, keyed by its `label` value."""
    base, pin = core.loki_endpoint()
    url = loki_query_url(
        base,
        logql,
        100,
        start=int((now - WINDOW_DAYS * 86400) * 1e9),
        end=int(now * 1e9),
        step="3600",
    )
    try:
        doc = as_object(core.fetch_parsed(url, resolve=pin), "homelab Loki response")
    except core.Unreadable as e:
        raise Unreadable("homelab Loki unread") from e
    if doc.get("status") != "success":
        raise Unreadable(f"homelab Loki: status {doc.get('status')!r}")
    counts = {}
    result = object_or_empty(doc.get("data")).get("result")
    for series in as_object_list(result, "homelab Loki result"):
        values = as_list(series.get("values") or [], "homelab Loki values")
        key = str(object_or_empty(series.get("metric")).get(label, ""))
        last = as_list(values[-1], "homelab Loki sample") if values else None
        counts[key] = int(float(str(last[1]))) if last else 0
    return counts


def read_counts(now: float) -> dict[str, int]:
    """Actions per raw reason in the window, after proving the bridge logged at all."""
    if not any(_metric(_ANY, now, "").values()):
        raise Unreadable(f"no autofix-bridge line in Loki in {WINDOW_DAYS}d")
    return _metric(_ACTIONS, now, "reason")


def item_reason_cite() -> str | None:
    """The `path:line` of autofix.py's `item_reason`, which names each reason."""
    text = (register.REPO / AUTOFIX).read_text()
    m = re.search(r"^def item_reason\(", text, re.MULTILINE)
    return f"{AUTOFIX}:{text.count(chr(10), 0, m.start()) + 1}" if m else None


def run(budget: Budget, now: float) -> Outcome:
    """Settle the window's autofix reasons that keep recurring."""
    gaps = find_gaps(read_counts(now), now, item_reason_cite())
    return register.settle("autofix", gaps, budget)
