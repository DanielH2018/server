"""Find Lidarr's dead music torrents, and remove one so Lidarr blocklists it and searches again.

Lidarr never fails a stalled download, so a torrent whose swarm has no peers stays in its queue
forever and no other release is searched. autofix.py runs this actuator each cycle: `scan` reads
qBittorrent's `lidarr` category, picks the dead torrents and matches each to its Lidarr queue
record, and `remove` deletes one record with `removeFromClient`, `blocklist` and re-search.

A torrent is dead when all of these hold (`is_dead`):

- qBittorrent reports it `stalledDL` or `metaDL`;
- it has been running, not queued, for at least `MIN_ACTIVE_SECONDS` (`time_active`);
- it has received no data for at least `MIN_IDLE_SECONDS` (`last_activity`).

`time_active` is what makes the rule safe: a torrent that sat queued for hours and has just
started counts only its running time, so it is never removed in its first minutes.

`scan` refuses to name anything dead while qBittorrent reports fewer than `MIN_DHT_NODES` DHT
nodes, because a dropped VPN tunnel stalls every torrent at once.

Tests: uv run pytest k8s/roles/autofix-bridge/tests/test_lidarr_stalls.py
"""

import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass

APP = "Lidarr"
CATEGORY = "lidarr"
DEAD_STATES = frozenset({"stalledDL", "metaDL"})
MIN_ACTIVE_SECONDS = 2 * 3600
MIN_IDLE_SECONDS = 3600
MIN_DHT_NODES = 10
# Above the queue Lidarr holds after a Spotify playlist import, about 100 albums.
QUEUE_PAGE_SIZE = 1000

# autofix.py's `_request(url, method=, headers=, data=)`: the parsed JSON body, or None.
Request = Callable[..., object]


@dataclass(frozen=True)
class Torrent:
    """One qBittorrent torrent in the `lidarr` category.

    Attributes:
        hash: The info-hash, lowercase, as qBittorrent reports it.
        name: The torrent's name.
        state: qBittorrent's state, such as `stalledDL`.
        progress: The fraction downloaded, 0 to 1.
        time_active: Seconds the torrent has spent running, not queued.
        last_activity: Epoch seconds of the last data it received or sent.
    """

    hash: str
    name: str
    state: str
    progress: float
    time_active: int
    last_activity: int


@dataclass(frozen=True)
class DeadRecord:
    """One dead torrent matched to the Lidarr queue record that removes it.

    Attributes:
        queue_id: The Lidarr queue record's id.
        torrent: The dead torrent.
    """

    queue_id: int
    torrent: Torrent

    @property
    def key(self) -> str:
        """The streak key, in autofix.py's `item_key` form."""
        return "%s:dl:%s" % (APP, self.torrent.hash)

    def reason(self, now: float) -> str:
        """The numbers that made the torrent dead, for the action log."""
        t = self.torrent
        return (
            f"{t.state}, {t.progress:.0%}, running {t.time_active / 3600:.1f}h, "
            f"no data for {(now - t.last_activity) / 3600:.1f}h"
        )


@dataclass(frozen=True)
class Scan:
    """What one cycle's read of qBittorrent and Lidarr found.

    Attributes:
        dead: The dead torrents with a queue record, longest idle first.
        untracked: Dead torrents with no Lidarr queue record, which nothing can remove.
        checked: The torrents in the `lidarr` category.
        refusal: Why the scan named nothing dead, or None when it judged every torrent.
    """

    dead: list[DeadRecord]
    untracked: int = 0
    checked: int = 0
    refusal: str | None = None

    def summary(self) -> str:
        """One clause for the cycle's verdict message."""
        if self.refusal:
            return "lidarr refused: %s" % self.refusal
        return "lidarr %d dead, %d untracked, %d checked" % (
            len(self.dead),
            self.untracked,
            self.checked,
        )


def parse_torrents(rows: object) -> list[Torrent]:
    """Torrents from qBittorrent's `torrents/info` rows.

    Raises:
        ValueError: The answer is not a list of rows.
    """
    if not isinstance(rows, list):
        raise ValueError("qBittorrent's torrents/info answered no list")
    return [
        Torrent(
            hash=row["hash"].lower(),
            name=row["name"],
            state=row["state"],
            progress=float(row["progress"]),
            time_active=int(row["time_active"]),
            last_activity=int(row["last_activity"]),
        )
        for row in rows
    ]


def full_records(page: object, what: str) -> list[dict]:
    """The records of one full Lidarr page.

    Raises:
        ValueError: The answer is not a page, or the page holds fewer records than Lidarr's
            total.
    """
    if not isinstance(page, dict):
        raise ValueError("Lidarr's %s answered no page" % what)
    records = page["records"]
    if page["totalRecords"] > len(records):
        raise ValueError(
            "Lidarr's %s holds %d records and returned %d"
            % (what, page["totalRecords"], len(records))
        )
    return records


def queue_ids(page: object) -> dict[str, int]:
    """{lowercase info-hash: queue record id} from one page of Lidarr's `queue`.

    Raises:
        ValueError: The answer is not a full page, so a dead torrent's record could be missing.
    """
    return {
        r["downloadId"].lower(): r["id"]
        for r in full_records(page, "queue")
        if r.get("downloadId")
    }


# DECIDED: the actuator reads qBittorrent for `time_active`, not Lidarr's queue alone. Lidarr's
# `added` is the grab time, and a torrent can wait hours in qBittorrent's queue before it starts,
# so a Lidarr-only rule would remove a magnet in its first minutes of fetching metadata.
def is_dead(torrent: Torrent, now: float) -> bool:
    """Whether `torrent` has run long enough with no data that its swarm is dead."""
    return (
        torrent.state in DEAD_STATES
        and torrent.time_active >= MIN_ACTIVE_SECONDS
        and now - torrent.last_activity >= MIN_IDLE_SECONDS
    )


def judge(torrents: list[Torrent], ids: dict[str, int], now: float) -> Scan:
    """The dead torrents with a queue record, longest idle first, and the count without one."""
    dead = sorted(
        (t for t in torrents if is_dead(t, now)), key=lambda t: t.last_activity
    )
    tracked = [DeadRecord(ids[t.hash], t) for t in dead if t.hash in ids]
    return Scan(dead=tracked, untracked=len(dead) - len(tracked), checked=len(torrents))


def scan(
    request: Request,
    lidarr: tuple[str, str],
    qbt: tuple[str, str],
    now: float,
) -> Scan:
    """Reads qBittorrent and Lidarr and judges every `lidarr` torrent.

    Args:
        request: autofix.py's `_request`.
        lidarr: Lidarr's (base URL, API key).
        qbt: qBittorrent's (base URL, WebUI API key, sent as a bearer header).
        now: Epoch seconds the idle times are measured to.

    Raises:
        ValueError: An app answered a shape its API never sends.
    """
    qbt_url, qbt_key = qbt
    qbt_headers = {"Authorization": "Bearer %s" % qbt_key}
    transfer = request(qbt_url + "/api/v2/transfer/info", headers=qbt_headers)
    if not isinstance(transfer, dict):
        raise ValueError("qBittorrent's transfer/info answered no object")
    if transfer["dht_nodes"] < MIN_DHT_NODES:
        return Scan(
            dead=[],
            refusal="qBittorrent reports %d DHT nodes, under %d; the tunnel may be down"
            % (transfer["dht_nodes"], MIN_DHT_NODES),
        )
    category = urllib.parse.urlencode({"category": CATEGORY})
    torrents = parse_torrents(
        request(qbt_url + "/api/v2/torrents/info?" + category, headers=qbt_headers)
    )
    lidarr_url, lidarr_key = lidarr
    page = request(
        "%s/api/v1/queue?page=1&pageSize=%d&includeUnknownArtistItems=true"
        % (lidarr_url, QUEUE_PAGE_SIZE),
        headers={"X-Api-Key": lidarr_key},
    )
    return judge(torrents, queue_ids(page), now)


# DECIDED: a removal re-searches even when the same release died before. Lidarr 3.1.6 stores the
# blocklist hash uppercase and compares it case-sensitively (Lidarr/Lidarr#6187), so it re-grabs
# that release; the cure is a Lidarr pin past #6190, not a skip here (#11532).
def remove(
    request: Request, lidarr: tuple[str, str], queue_id: int, *, dismiss: bool = False
) -> None:
    """Removes a queue record from Lidarr and qBittorrent, blocklists it, and searches again.

    With `dismiss`, drops only the queue record: the download stays in qBittorrent, and
    nothing is blocklisted or searched.
    """
    lidarr_url, lidarr_key = lidarr
    query = urllib.parse.urlencode(
        {
            "removeFromClient": str(not dismiss).lower(),
            "blocklist": str(not dismiss).lower(),
            "skipRedownload": str(dismiss).lower(),
        }
    )
    request(
        "%s/api/v1/queue/bulk?%s" % (lidarr_url, query),
        method="DELETE",
        headers={"X-Api-Key": lidarr_key},
        data={"ids": [queue_id]},
    )
