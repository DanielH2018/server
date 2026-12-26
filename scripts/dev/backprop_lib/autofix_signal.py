"""The autofix signal: one reason that keeps making autofix-bridge blocklist releases.

autofix-bridge logs each action as `Blocklisted + re-searched [<App>] <release> — <reason>
(...)`. This signal counts those lines per app and reason in the homelab Loki with a LogQL
metric query, so no line limit cuts it short. A reason is normalised before it is counted: the
text after its first colon names one release, and digits name one episode, so both go. A
reason that drove at least ACTION_BUDGET actions in the window is a gap.

Each action is the bridge doing its job, so the fix for a recurring reason is usually upstream
of the bridge. Three actuators write reasons, and `source` names the one behind a line: the
Sonarr and Radarr queue, Lidarr's dead torrents and Lidarr's failed imports. The finding cites
the code that writes the reason and says where that actuator's fix usually lies.
A window with no autofix-bridge line at all is unreadable, because the bridge logs every cycle.
"""

import re
from collections.abc import Callable
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from dev.backprop_lib import register
from dev.backprop_lib.register import Budget, Gap, Outcome
from lib import observability
from lib.obs_api import loki_query_url
from lib.json_types import as_list, as_object, as_object_list, object_or_empty

WINDOW_DAYS = 7
# Actions for one reason in WINDOW_DAYS before it is a gap.
ACTION_BUDGET = 10
SCOPE = "autofix-bridge"
WHAT = "autofix reason(s) over their weekly action budget, last 7d"
_FILES = "k8s/roles/autofix-bridge/files"
_SELECTOR = '{container="autofix-bridge"}'
_ACTIONS = (
    f'sum by (app, reason) (count_over_time({_SELECTOR} |= "Blocklisted" '
    f'| regexp "re-searched \\\\[(?P<app>[A-Za-z]+)\\\\] .*?— (?P<reason>.+?) \\\\(" '
    f"[{WINDOW_DAYS}d]))"
)
_ANY = f"sum(count_over_time({_SELECTOR} [{WINDOW_DAYS}d]))"


class Unreadable(Exception):
    """The homelab Loki could not be read, or held no autofix-bridge line in the window."""


@dataclass(frozen=True)
class Source:
    """The actuator behind an action's reason.

    Attributes:
        path: the file that writes the reason.
        definition: a multiline regex for the line in `path` that writes it.
        remedy: where a recurring reason from this actuator is usually fixed, as finding prose.
    """

    path: str
    definition: str
    remedy: str


ARR_QUEUE = Source(
    f"{_FILES}/autofix.py",
    r"^def item_reason\(",
    "A reason that recurs means the *arr stack keeps grabbing a release it then has to throw "
    "away, so the fix is usually upstream: a quality or release profile, or a Sonarr or Radarr "
    "setting, not the bridge.",
)
DEAD_TORRENT = Source(
    f"{_FILES}/lidarr_stalls.py",
    r"^    def reason\(",
    "This reason is the Lidarr actuator removing a torrent whose swarm sent no data, so "
    "Lidarr blocklists it and searches again. A release that repeats in the list below is "
    "Lidarr grabbing the release it just blocklisted: Lidarr 3.1.6 compares info hashes "
    "case-sensitively ([Lidarr/Lidarr#6187](https://github.com/Lidarr/Lidarr/issues/6187)), "
    "and the fix is a lidarr pin that includes "
    "[Lidarr/Lidarr#6190](https://github.com/Lidarr/Lidarr/pull/6190). "
    "`docs/monitoring/alerting/autofix-bridge-actuators.md` records the ruling to wait for it "
    "rather than change the bridge. Many different releases mean the indexers keep offering "
    "torrents with no seeders.",
)
FAILED_IMPORT = Source(
    f"{_FILES}/lidarr_imports.py",
    r"^def plan\(",
    "This reason is the Lidarr import actuator blocklisting a download whose files fit no "
    "release of its album, so the fix is usually upstream: Lidarr's release profile or the "
    "indexers it searches, not the bridge.",
)
SOURCES = (ARR_QUEUE, DEAD_TORRENT, FAILED_IMPORT)
# The shape of `lidarr_stalls.DeadRecord.reason`: the qBittorrent state, progress, run time.
_DEAD_TORRENT_REASON = re.compile(r"\w+, \d+%, running ")


def source(app: str, reason: str) -> Source:
    """The actuator that wrote `reason` on an `app` action line. Pure."""
    if app != "Lidarr":
        return ARR_QUEUE
    if _DEAD_TORRENT_REASON.match(reason):
        return DEAD_TORRENT
    return FAILED_IMPORT


def normalise(reason: str) -> str:
    """The reason with its release-specific tail and its numbers removed. Pure."""
    head = reason.split(":", 1)[0]
    return re.sub(r"\s+", " ", re.sub(r"\d+", "N", head)).strip()


def find_gaps(
    counts: Mapping[tuple[str, str], int],
    now: float,
    cites: Mapping[Source, str | None],
) -> list[Gap]:
    """The normalised reasons that drove at least ACTION_BUDGET actions. Pure.

    Args:
        counts: actions per (app, raw reason) in the window.
        now: epoch seconds the window ends at.
        cites: the `path:line` that writes the reason, for each source.
    """
    merged: dict[str, int] = {}
    sources: dict[str, Source] = {}
    for (app, reason), n in counts.items():
        key = normalise(reason)
        merged[key] = merged.get(key, 0) + n
        sources.setdefault(key, source(app, reason))
    until = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d %H:%M")
    gaps = []
    for reason, n in merged.items():
        if n < ACTION_BUDGET:
            continue
        cite = cites.get(sources[reason])
        detail = (
            f'autofix-bridge blocklisted and re-searched a release {n} times for "{reason}" '
            f"in the {WINDOW_DAYS} days to {until} UTC. Its budget is {ACTION_BUDGET}.\n\n"
            f"Each action is the bridge working as designed. {sources[reason].remedy} "
            f"The reason is named in `{cite}`.\n\n"
            "To list the actions, run `uv run python scripts/diagnostics/probe.py loki-query "
            f"--since {WINDOW_DAYS}d --limit 500 '{_SELECTOR} |= \"Blocklisted\"'`."
        )
        gaps.append(
            Gap(
                name=reason,
                scope=SCOPE,
                suffix=register.TITLE_SUFFIXES["autofix"],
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


type Metric = Callable[[str, float, tuple[str, ...]], dict[tuple[str, ...], int]]


def _metric(
    logql: str, now: float, labels: tuple[str, ...]
) -> dict[tuple[str, ...], int]:
    """Each series' count at the end of the window, keyed by its `labels` values."""
    base, pin = observability.loki_endpoint()
    url = loki_query_url(
        base,
        logql,
        100,
        start=int((now - WINDOW_DAYS * 86400) * 1e9),
        end=int(now * 1e9),
        step="3600",
    )
    try:
        doc = as_object(
            observability.CLIENT.parsed(url, resolve=pin), "homelab Loki response"
        )
    except observability.Unreadable as e:
        raise Unreadable("homelab Loki unread") from e
    if doc.get("status") != "success":
        raise Unreadable(f"homelab Loki: status {doc.get('status')!r}")
    counts = {}
    result = object_or_empty(doc.get("data")).get("result")
    for series in as_object_list(result, "homelab Loki result"):
        values = as_list(series.get("values") or [], "homelab Loki values")
        metric = object_or_empty(series.get("metric"))
        key = tuple(str(metric.get(label, "")) for label in labels)
        last = as_list(values[-1], "homelab Loki sample") if values else None
        counts[key] = int(float(str(last[1]))) if last else 0
    return counts


def read_counts(now: float, metric: Metric = _metric) -> dict[tuple[str, str], int]:
    """Actions per (app, raw reason) in the window, after proving the bridge logged at all."""
    if not any(metric(_ANY, now, ()).values()):
        raise Unreadable(f"no autofix-bridge line in Loki in {WINDOW_DAYS}d")
    return {
        (app, reason): n
        for (app, reason), n in metric(_ACTIONS, now, ("app", "reason")).items()
    }


def cite_of(src: Source) -> str | None:
    """The `path:line` of the line in `src.path` that writes the reason."""
    text = (register.REPO / src.path).read_text()
    m = re.search(src.definition, text, re.MULTILINE)
    return f"{src.path}:{text.count(chr(10), 0, m.start()) + 1}" if m else None


def run(budget: Budget, now: float) -> Outcome:
    """Settle the window's autofix reasons that keep recurring."""
    gaps = find_gaps(read_counts(now), now, {s: cite_of(s) for s in SOURCES})
    return register.settle("autofix", gaps, budget)
