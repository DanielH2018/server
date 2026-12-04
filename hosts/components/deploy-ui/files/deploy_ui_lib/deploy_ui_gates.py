"""The two facts every landing meets after its merge: the deploy hold and master CI.

The hold comes from Prometheus, where monitor-bridge's deploy-pipeline exporter already keeps
`DEPLOY_HOLD` as two gauges, so it costs no GitHub call. No reader keeps master CI, so that is
one `gh run list`, reduced by `ci_verdict.ci_state` as `probe.py landing` reduces it.
`GateReader` caches both for `CACHE_S`, however many tabs poll.
"""

import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from ci_verdict import WorkflowRun, ci_state

from deploy_ui_lib.deploy_ui_reads import Unavailable

CACHE_S = 60
# The master CI runs one read lists: the newest decides the gauge, and every green one among
# them can show `prod` caught up past a landing, so a merge after it does not re-flag its row.
GREEN_PAGE = 20

HOLD_QUERY = (
    '{__name__=~"homelab_deploy_(hold_active|hold_age_seconds|unpromoted_age_seconds'
    '|read_timestamp_seconds|last_good_pushed_timestamp_seconds)",job="deploy-pipeline"}'
)
MASTER_CI = (
    "gh",
    "run",
    "list",
    "--branch",
    "master",
    "--workflow",
    "ci.yml",
    "--limit",
    str(GREEN_PAGE),
    "--json",
    "status,conclusion,headSha,url,createdAt,updatedAt",
)


_CI_TONES = {"green": "ok", "red": "bad"}


@dataclass(frozen=True)
class Hold:
    """`DEPLOY_HOLD`, as the exporter last read it.

    Attributes:
        active: whether the variable reads anything but `none`.
        age_s: the seconds since it was last written while a hold stands, else 0.
        promoted_before: the epoch second before which every master commit that went green
            is in `prod`, as of the exporter's last cycle, or None when the exporter has no
            reading. It is the cycle's read time less the unpromoted age, never the time of
            the scrape or of this read, so a commit that went green after the cycle is never
            counted as held.
        last_good_pushed_at: the epoch second `last-good`'s commit was pushed to master, or
            None when the exporter has no reading.
    """

    active: bool
    age_s: int
    promoted_before: float | None
    last_good_pushed_at: float | None

    @classmethod
    def parse(cls, raw: str) -> "Hold":
        """The hold from a Prometheus instant-query answer.

        Raises:
            ValueError: the answer is not JSON, or carries no `homelab_deploy_hold_active`
                series, which is how the exporter reports a read of the variable that failed.
        """
        found = {
            r["metric"]["__name__"]: float(r["value"][1])
            for r in json.loads(raw)["data"]["result"]
        }
        if "homelab_deploy_hold_active" not in found:
            raise ValueError("Prometheus has no homelab_deploy_hold_active series")
        lag = found.get("homelab_deploy_unpromoted_age_seconds")
        read_at = found.get("homelab_deploy_read_timestamp_seconds")
        return cls(
            active=found["homelab_deploy_hold_active"] == 1,
            age_s=int(found.get("homelab_deploy_hold_age_seconds", 0)),
            promoted_before=None if lag is None or read_at is None else read_at - lag,
            last_good_pushed_at=found.get(
                "homelab_deploy_last_good_pushed_timestamp_seconds"
            ),
        )


@dataclass(frozen=True)
class GreenRun:
    """A master CI run that passed.

    Attributes:
        pushed_at: the epoch second the run was created, when its commit was pushed. A re-run
            keeps it, so it orders the commits, where the green time does not.
        green_at: the epoch second the run went green.
    """

    pushed_at: float
    green_at: float


@dataclass(frozen=True)
class MasterCI:
    """The newest `ci.yml` run on master.

    Attributes:
        state: `ci_verdict.ci_state`'s word for the run.
        tone: how the page colours it: `ok`, `bad`, or `warn` while there is no verdict.
        sha: the first eight characters of the commit the run tested, or "".
        url: the run's page, or "".
        green_runs: each listed run that passed, newest first.
    """

    state: str
    tone: str
    sha: str
    url: str
    green_runs: tuple[GreenRun, ...]

    @classmethod
    def parse(cls, raw: str) -> "MasterCI":
        """The newest run from `gh run list --json`; an empty list is `pending`, never green.

        Raises:
            ValueError: a green run's `updatedAt` is not an ISO 8601 time.
        """
        raws = json.loads(raw)
        runs = [WorkflowRun.parse(r) for r in raws]
        newest = runs[0] if runs else None
        state = ci_state(newest)
        return cls(
            state=state,
            tone=_CI_TONES.get(state, "warn"),
            sha=newest.head_sha[:8] if newest else "",
            url=newest.url if newest else "",
            green_runs=tuple(
                GreenRun(
                    run.created_at.timestamp(),
                    datetime.fromisoformat(r["updatedAt"]).timestamp(),
                )
                for run, r in zip(runs, raws, strict=True)
                if ci_state(run) == "green"
            ),
        )


@dataclass(frozen=True)
class Prod:
    """Which green master commits `prod` holds, as one read of the gates says.

    Attributes:
        promoted_before: the epoch second before which every master commit that went green
            is in `prod`, or None while the exporter's gauge cannot be read.
        green_runs: each run that passed in the newest page of master CI runs; empty while
            master CI cannot be read.
        soaked_through: the epoch second `last-good`'s commit was pushed, or None while a
            hold stands, or the hold or `last-good` cannot be read. No soak passes under a
            hold, and a hold a failed soak set stands until the operator clears it.
    """

    promoted_before: float | None
    green_runs: tuple[GreenRun, ...]
    soaked_through: float | None

    def holds_green_before(self, at: float) -> bool:
        """Whether `prod` holds every master commit that went green before `at`."""
        return self.promoted_before is not None and at < self.promoted_before

    def holds_green_pushed_after(self, at: float) -> bool:
        """Whether `prod` holds a green master commit pushed after `at`.

        Master is linear, so such a commit contains every commit pushed before `at`.
        """
        return any(
            at < r.pushed_at and self.holds_green_before(r.green_at)
            for r in self.green_runs
        )

    def soaked_past(self, at: float) -> bool:
        """Whether a soak passed on a master commit pushed after `at`, with no hold standing.

        `promote` moves `last-good` only once a soak passes. Master is linear, so a commit
        pushed after `at` contains every commit pushed before it. A soak that passes on a
        commit pushed at `at` itself does not count, so a merge commit that soaks again
        keeps its row until a later commit soaks.
        """
        return self.soaked_through is not None and at < self.soaked_through


@dataclass(frozen=True)
class Gates:
    """One read of both gates; a gate that could not be read is None beside its reason."""

    hold: Hold | None
    hold_unavailable: str
    master_ci: MasterCI | None
    master_ci_unavailable: str

    def prod(self) -> Prod:
        """What `prod` and `last-good` hold, from the exporter's last cycle and master's runs."""
        hold = self.hold
        return Prod(
            hold.promoted_before if hold else None,
            self.master_ci.green_runs if self.master_ci else (),
            hold.last_good_pushed_at if hold and not hold.active else None,
        )


def _attempt[T](read: Callable[[], T]) -> tuple[T | None, str]:
    try:
        return read(), ""
    except (Unavailable, ValueError, KeyError, TypeError, IndexError) as exc:
        return None, str(exc) or type(exc).__name__


class GateReader:
    """The hold and master CI, read once per `cache_s` however many callers ask.

    Args:
        out: `App._out`, which runs an argv in the repo and raises `Unavailable`.
        prom_url: Prometheus's base URL, or "" where none is configured.
        cache_s: how long one read answers for.
    """

    def __init__(
        self, out: Callable[..., str], prom_url: str, cache_s: float = CACHE_S
    ) -> None:
        self._out, self._prom_url, self._cache_s = out, prom_url, cache_s
        self._lock = threading.Lock()
        self._cache: tuple[float, Gates] | None = None

    def __call__(self) -> Gates:
        """Each gate, or why it could not be read, so one failed read leaves the other."""
        with self._lock:
            if self._cache is not None:
                at, cached = self._cache
                if time.monotonic() - at < self._cache_s:
                    return cached
            found = Gates(*_attempt(self._hold), *_attempt(self._master_ci))
            self._cache = (time.monotonic(), found)
            return found

    def _hold(self) -> Hold:
        if not self._prom_url:
            raise Unavailable("DEPLOY_UI_PROM is not set")
        query = ["--data-urlencode", f"query={HOLD_QUERY}"]
        url = f"{self._prom_url}/api/v1/query"
        return Hold.parse(
            self._out(["curl", "-fsS", "--max-time", "5", "-G", url, *query], 10)
        )

    def _master_ci(self) -> MasterCI:
        return MasterCI.parse(self._out(list(MASTER_CI), 15))
