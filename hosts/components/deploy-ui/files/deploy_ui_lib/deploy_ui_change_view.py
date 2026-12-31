"""The reads and caches behind `/api/changes`; `deploy_ui_changes` maps what they find to rows.

The fan-out batches come from `fanout.py board`, run in the primary checkout here and
over ssh on each host in `Config.fanout_remotes`, because an orchestrator keeps its run
manifests in its own home. They are cached for `Config.board_cache_s`, so every open tab
shares one read.

The view also takes the page's two writes on a row, `dismiss` and `restore`, which the
daemon keeps in `deploy_ui_dismissals`.
"""

import dataclasses
import json
import threading
import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING

from deploy_ui_lib.deploy_ui_changes import (
    CLOSED,
    MERGED,
    BatchRow,
    Stage,
    change_rows,
)
from deploy_ui_lib.deploy_ui_dismissals import FILE_NAME, Dismissals
from deploy_ui_lib.deploy_ui_gates import Gates
from deploy_ui_lib import deploy_ui_reads as reads
from deploy_ui_lib import deploy_ui_writes as writes
from deploy_ui_lib import deploy_ui_states as states
from deploy_ui_lib.deploy_ui_reads import CheckoutLags, Unavailable

if TYPE_CHECKING:
    from deploy_ui import Config

BOARD = ("uv", "run", "python", "scripts/dev/fanout.py", "board")
BOARD_TIMEOUT_S = 45
# How many PRs one read asks GitHub about, so an outage costs a poll a bounded wait.
LEFT_LOOKUPS = 3


@dataclasses.dataclass(frozen=True)
class Board:
    """One read of every host's fan-out batches.

    Attributes:
        rows: the batches, or None when no host's read answered.
        unavailable: why a host's read or a host did not answer; "" when all did.
        lagging: each host whose checkout's code does not take `board` yet; "" when none.
    """

    rows: list[BatchRow] | None
    unavailable: str
    lagging: str


@dataclasses.dataclass(frozen=True)
class Left:
    """How GitHub said a PR left the open list, and the landing it was asked about for.

    Attributes:
        state: `CLOSED` or `MERGED`.
        landing: the `Ended.landing` key of the PR's newest ended landing at the lookup.
    """

    state: str
    landing: str

    def holds_for(self, landing: str) -> bool:
        """Whether the answer still stands beside `landing`, the PR's newest ended one.

        A closed PR can be reopened and landed again. A merge is final.
        """
        return self.state == MERGED or self.landing == landing


class ChangeView:
    """One row per open change, from the PR list, the landing records and the fan-out batches.

    Args:
        config: the daemon's `Config`.
        out: `App._out`, which runs an argv in the repo and raises `Unavailable`.
        prs: `App.open_prs`, the cached open PR list.
        land_status: `App.land_status`, the cached `land.sh --status` read.
        titles: the PR titles `App` has fetched.
        fetch_title: `App._pr_title`, which reads one PR's title and adds it to `titles`.
        gates: `App.gates`, the cached read of the deploy hold and what `prod` holds.
        now: the clock.
    """

    def __init__(
        self,
        config: Config,
        out: Callable[..., str],
        prs: Callable[[], tuple[list[reads.PrRow], bool]],
        land_status: Callable[[], states.Status],
        titles: dict[str, str],
        fetch_title: Callable[[str], str],
        gates: Callable[[], Gates],
        now: Callable[[], float],
    ) -> None:
        self.cfg, self._out, self._prs = config, out, prs
        self._status = land_status
        self._titles, self._fetch_title, self.now = titles, fetch_title, now
        self._gates = gates
        # Each PR seen closed or merged; a PR is asked about once it has left the open list.
        self._left: dict[str, Left] = {}
        # Each branch an open PR was seen on: the merge drops the PR from `gh pr list`.
        self._branch_prs: dict[str, str] = {}
        self._board_lock = threading.Lock()
        self._board_cache: tuple[float, Board] | None = None
        self.dismissals = Dismissals(config.state_dir / FILE_NAME)
        # Each `dismiss` key the last `changes()` rows carried, to its row's PR.
        self._dismissable: dict[str, str] = {}

    def changes(self) -> dict:
        """The rows, the stage names in the pipeline's order, and why a source was not read.

        Each source that cannot be read is named in its own `*_unavailable` field and leaves
        the rows the others give: the PR list, the landing records, the fan-out batches.
        """
        now = self.now()
        try:
            (prs, _cached), prs_unavailable = self._prs(), ""
            self._branch_prs.update({p.branch: str(p.number) for p in prs})
            if len(prs) == reads.PR_LIMIT:
                prs_unavailable = f"only the newest {reads.PR_LIMIT} were read"
        except Unavailable as exc:
            prs, prs_unavailable = None, str(exc)
        found = self._status()
        board = self._board()
        prod = self._gates().prod()
        landings = {r.pr: r.landing for r in found.ended}
        complete = not found.unavailable and not found.lagging
        dismissed, dismissals_unavailable = self.dismissals.read(
            {r.landing for r in found.ended} if complete else None
        )

        def rows_now() -> list:
            return change_rows(
                prs,
                found,
                board.rows,
                dict(self._branch_prs),
                self._titles,
                now,
                self._left_as(landings),
                prod,
                dismissed,
            )

        rows = rows_now()
        listed = {str(p.number) for p in prs or ()}
        flagged = {
            r.pr for r in rows if r.needs_action and r.stage == Stage.ENDED and r.pr
        }
        gone = {pr: landings[pr] for pr in flagged - listed}
        if prs is not None and self._see_left(gone):
            rows = rows_now()
        # One lookup a read, so a GitHub outage costs each poll one timeout, not one a row.
        untitled = next((n for n, r in enumerate(rows) if r.pr and not r.title), None)
        if untitled is not None:
            row = rows[untitled]
            rows[untitled] = dataclasses.replace(row, title=self._fetch_title(row.pr))
        self._dismissable = {r.dismiss: r.pr for r in rows if r.dismiss}
        return {
            "changes": [dataclasses.asdict(r) for r in rows],
            "stages": [str(s) for s in Stage],
            "hosts": [self.cfg.hostname, *self.cfg.fanout_remotes],
            "prs_unavailable": prs_unavailable,
            "landings_unavailable": found.unavailable,
            "landings_lagging": found.lagging,
            "batches_unavailable": board.unavailable,
            "batches_lagging": board.lagging,
            "dismissals_unavailable": dismissals_unavailable,
        }

    def dismiss(self, body: dict) -> tuple[int, str]:
        """Store that the operator applied by hand what the landing `body["landing"]` names.

        Only a key a row of `changes()` carries as `dismiss` takes it, so the rows decide
        which landings are dismissable. A key the last rows lack, as after a restart,
        rebuilds them once before it is refused.

        Raises:
            Unavailable: the status read failed, or the dismissal cannot be stored.
        """
        key, found = str(body.get("landing") or ""), self._status()
        if found.turn is None:
            raise Unavailable(found.unavailable or found.lagging)
        if key not in self._dismissable:
            self.changes()
        pr = self._dismissable.get(key)
        if pr is None:
            return 409, f"{key!r} is not a landing that waits on an apply by hand"
        self.dismissals.dismiss(key, self.now())
        writes.audit(f"action=dismiss pr={pr} landing={key}")
        return 200, f"dismissed #{pr}: the apply by hand is done"

    def restore(self, body: dict) -> tuple[int, str]:
        """Drop the dismissal of the landing `body["landing"]` names, which flags it again.

        Raises:
            Unavailable: the dismissal cannot be read or dropped.
        """
        key = str(body.get("landing") or "")
        if not self.dismissals.restore(key):
            return 409, f"{key!r} is not a dismissed landing"
        writes.audit(f"action=restore landing={key}")
        return 200, f"restored {key}: it needs its apply by hand again"

    def _left_as(self, landings: Mapping[str, str]) -> dict[str, str]:
        """`CLOSED` or `MERGED` for each PR in `landings` whose remembered answer still holds.

        Args:
            landings: each PR, to the key of its newest ended landing.
        """
        return {
            pr: left.state
            for pr, landing in landings.items()
            if (left := self._left.get(pr)) and left.holds_for(landing)
        }

    def _see_left(self, gone: Mapping[str, str]) -> bool:
        """Ask GitHub how each flagged PR in `gone` left the open list; whether any answered.

        Only a PR whose ended landing still needs an action is asked about, a few a read. A
        merged PR is asked about once for the daemon's life, and a closed one once for each
        landing. A lookup that fails, or still answers `OPEN` beside a stale PR list, is asked
        again at a later read.

        Args:
            gone: each PR to ask about, to the key of its newest ended landing.
        """
        answered = False
        unasked = sorted(gone.keys() - self._left_as(gone).keys(), key=int)
        for pr in unasked[:LEFT_LOOKUPS]:
            try:
                state = self._out(
                    ["gh", "pr", "view", pr, "--json", "state", "--jq", ".state"], 10
                ).strip()
            except Unavailable:
                break
            if state in (CLOSED, MERGED):
                self._left[pr] = Left(state, gone[pr])
                answered = True
        return answered

    def _board(self) -> Board:
        """The fan-out batches from every host's manifests, cached."""
        with self._board_lock:
            if self._board_cache is not None:
                at, cached = self._board_cache
                if time.monotonic() - at < self.cfg.board_cache_s:
                    return cached
            sources: dict[str, list[str]] = {self.cfg.hostname: list(BOARD)}
            for host in self.cfg.fanout_remotes:
                ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", host]
                sources[host] = [*ssh, f"cd {self.cfg.repo} && {' '.join(BOARD)}"]
            found: dict[tuple[str, str], BatchRow] = {}
            failed, lagging = [], []
            answered = False
            for where, argv in sources.items():
                try:
                    raw = json.loads(self._out(argv, BOARD_TIMEOUT_S))
                    rows = [BatchRow.parse(r) for r in raw]
                except CheckoutLags as exc:
                    lagging.append(f"{where}: {exc}")
                    continue
                except (Unavailable, KeyError, TypeError, ValueError) as exc:
                    failed.append(f"{where}'s manifests: {str(exc)[:200]}")
                    continue
                answered = True
                found.update({(r.host, r.batch): r for r in rows})
            unread = sorted({r.host for r in found.values() if r.running is None})
            failed += [f"{host} did not answer for its batches" for host in unread]
            result = Board(
                list(found.values()) if answered else None,
                "; ".join(failed),
                "; ".join(lagging),
            )
            self._board_cache = (time.monotonic(), result)
            return result
