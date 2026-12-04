"""Search Lidarr's indexers for a few of its missing albums at a time.

Lidarr searches an album's indexers once, when the album is added. After that only RSS sync
runs, which sees new uploads alone, so an album nothing matched on its first search is never
searched on the torrent indexers again. autofix.py runs this actuator each cycle: `pick`
chooses up to a batch of monitored missing albums, the least recently searched first, and
`search` sends them to Lidarr as one `AlbumSearch` command.

Lidarr's own `lastSearchTime` paces it. `pick` chooses nothing while any missing album was
searched within the interval, so a pod restart does not search again early. An album with a
Lidarr queue record is skipped, since a search for it would only re-grab what is queued.

Tests: uv run pytest k8s/roles/autofix-bridge/tests/test_lidarr_backlog.py
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

APP = "Lidarr"
# Above the Wanted list after a Spotify playlist import, a few hundred albums.
PAGE_SIZE = 1000

# autofix.py's `_request(url, method=, headers=, data=)`: the parsed JSON body, or None.
Request = Callable[..., object]


@dataclass(frozen=True)
class Album:
    """One monitored album Lidarr lists as missing.

    Attributes:
        id: Lidarr's album id.
        name: "Artist - Title", for the report.
        last_search: Epoch seconds of Lidarr's last search for it, or None if never searched.
    """

    id: int
    name: str
    last_search: float | None


@dataclass(frozen=True)
class Pick:
    """The albums one cycle searches, or what held the search back.

    Attributes:
        albums: The albums to search, least recently searched first.
        missing: How many monitored albums Lidarr lists as missing.
        held_by: The album searched within the interval that holds this cycle, if any.
    """

    albums: list[Album]
    missing: int
    held_by: Album | None = None

    def summary(self, now: float) -> str:
        """One clause for the cycle's verdict message."""
        if self.held_by is not None and self.held_by.last_search is not None:
            return "backlog held: %s searched %.1fh ago" % (
                self.held_by.name,
                (now - self.held_by.last_search) / 3600,
            )
        return "backlog %d of %d missing" % (len(self.albums), self.missing)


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


def parse_missing(page: object) -> list[Album]:
    """Albums from one page of Lidarr's `wanted/missing`.

    Raises:
        ValueError: The answer is not a full page.
    """
    return [
        Album(
            id=r["id"],
            name="%s - %s" % (r["artist"]["artistName"], r["title"]),
            last_search=(
                datetime.fromisoformat(r["lastSearchTime"]).timestamp()
                if r.get("lastSearchTime")
                else None
            ),
        )
        for r in full_records(page, "wanted/missing")
    ]


def queued_album_ids(page: object) -> frozenset[int]:
    """The album ids with a record in one page of Lidarr's `queue`.

    Raises:
        ValueError: The answer is not a full page.
    """
    return frozenset(
        r["albumId"]
        for r in full_records(page, "queue")
        if r.get("albumId") is not None
    )


def choose(
    albums: list[Album], queued: frozenset[int], now: float, interval: int, batch: int
) -> Pick:
    """Up to `batch` unqueued albums, never-searched first, then the least recently searched.

    Chooses none while any album was searched less than `interval` seconds before `now`.
    """
    recent = [
        a
        for a in albums
        if a.last_search is not None and now - a.last_search < interval
    ]
    if recent:
        return Pick(
            [], len(albums), held_by=max(recent, key=lambda a: a.last_search or 0)
        )
    waiting = [a for a in albums if a.id not in queued]
    waiting.sort(key=lambda a: (a.last_search is not None, a.last_search or 0))
    return Pick(waiting[:batch], len(albums))


def pick(
    request: Request, lidarr: tuple[str, str], now: float, interval: int, batch: int
) -> Pick:
    """Reads Lidarr's missing albums and queue, and chooses this cycle's batch.

    Raises:
        ValueError: Lidarr answered a shape its API never sends.
    """
    url, key = lidarr
    headers = {"X-Api-Key": key}
    missing = request(
        "%s/api/v1/wanted/missing?page=1&pageSize=%d&monitored=true&includeArtist=true"
        % (url, PAGE_SIZE),
        headers=headers,
    )
    queue = request(
        "%s/api/v1/queue?page=1&pageSize=%d" % (url, PAGE_SIZE), headers=headers
    )
    return choose(parse_missing(missing), queued_album_ids(queue), now, interval, batch)


def search(request: Request, lidarr: tuple[str, str], albums: list[Album]) -> None:
    """Asks Lidarr to search its indexers for `albums`, as one `AlbumSearch` command."""
    url, key = lidarr
    request(
        "%s/api/v1/command" % url,
        method="POST",
        headers={"X-Api-Key": key},
        data={"name": "AlbumSearch", "albumIds": [a.id for a in albums]},
    )
