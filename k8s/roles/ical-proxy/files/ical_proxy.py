"""Flask proxy that republishes ICS calendar feeds Homepage can render directly.

Fetches three Google Calendar ICS feeds and one Obsidian Tasks gist feed on a background
refresh loop, parses each and writes it out again, and serves the cached, processed result at
/calendar{1,2,3,4}.ics. A long timed event of the first three feeds gets an all-day event for
its later days. Each VTODO of the Obsidian feed gets a clickable link, a stable UID and a due
date, and loses LOCATION.

A failed refresh keeps serving the last good copy, so /calendar<n>.ics answers 200 however
stale it is. /health answers 503, naming each stale feed, once a configured feed has gone
STALE_AFTER_INTERVALS refresh intervals without a successful refresh. blackbox-exporter probes it.

Usage:

    python ical_proxy.py

Takes no arguments. The pod mounts this file from a ConfigMap and runs it as the container
command. It fetches every feed once, then serves on port 5000 until killed. A feed that has
never loaded is retried sooner than the next refresh. `-h` and `--help` print this text and
exit 0.

Environment (all optional; the deployment sets them from env-secret and the manifest):

    GOOGLE_ICS_URL      first Google Calendar ICS feed, served at /calendar1.ics
    GOOGLE_ICS_URL_2    second Google Calendar ICS feed, served at /calendar2.ics
    HOLIDAYS_ICS_URL    public holidays ICS feed, served at /calendar3.ics
    OBSIDIAN_GIST_URL   Obsidian Tasks gist feed, served at /calendar4.ics
    REFRESH_INTERVAL    seconds between feed refreshes (default 900)
    TZ                  the zone whose date an undated Obsidian task is due on (default UTC)
"""

import sys

# Answer --help before the imports below, which need Flask, requests and icalendar installed.
if __name__ == "__main__":
    if any(arg in ("-h", "--help") for arg in sys.argv[1:]):
        print((__doc__ or "").strip())
        sys.exit(0)

from flask import Flask, Response
import icalendar
from icalendar.parser import Contentlines
import requests, threading, time, os, re, hashlib

from collections.abc import Callable, Iterator
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

app = Flask(__name__)

GOOGLE_ICS_URL = os.environ.get("GOOGLE_ICS_URL", "")
GOOGLE_ICS_URL_2 = os.environ.get("GOOGLE_ICS_URL_2", "")
HOLIDAYS_ICS_URL = os.environ.get("HOLIDAYS_ICS_URL", "")
OBSIDIAN_GIST_URL = os.environ.get("OBSIDIAN_GIST_URL", "")
REFRESH_INTERVAL = int(os.environ.get("REFRESH_INTERVAL", "900"))

# Three intervals, so one pass slowed by its fetch timeouts never reads as stale.
STALE_AFTER_INTERVALS = 3

# The wait before the first retry of a feed that has never loaded.
FIRST_RETRY_SECONDS = 60

initial_fetch_done = threading.Event()

cached_ics = {"1": "", "2": "", "3": "", "4": ""}

# time.monotonic() of each feed's last successful refresh. STARTED stands in for a feed that has
# never refreshed.
STARTED = time.monotonic()
last_refreshed: dict[str, float] = {}

# Stop at whitespace or the closing quote of the malformed ALTREP obsidian-ical-plugin puts in
# LOCATION.
OBSIDIAN_URI_RE = re.compile(r'obsidian://[^\s"]+')

# Tags drive Obsidian's Tasks queries and are calendar noise; the leading \s* avoids a double space.
TOD_TAG_RE = re.compile(r"\s*#tod/\S+")

RAW_TODO_TEXT_RE = re.compile(r"(SUMMARY|DESCRIPTION)(?:;[^:]*)?:(.*)")

VAULT_PARAM_RE = re.compile(r"vault=[^&\s]*&?")


CENTRAL = ZoneInfo("America/Chicago")
LONG_EVENT = timedelta(hours=20)


def central(moment: datetime) -> datetime:
    """Returns moment in US Central time; a moment with no zone is already Central."""
    if moment.tzinfo is None:
        return moment.replace(tzinfo=CENTRAL)
    return moment.astimezone(CENTRAL)


def later_days(event: icalendar.Event) -> icalendar.Event | None:
    """Returns an all-day event for a long timed event's days after its first, or None.

    Homepage shows a timed event on its first day only. An event is long at LONG_EVENT. A
    repeating event and an edited instance of one get none.
    """
    if "RRULE" in event or "RECURRENCE-ID" in event:
        return None
    start, end = event.start, event.end
    if not isinstance(start, datetime) or not isinstance(end, datetime):
        return None
    start, end = central(start), central(end)
    if end.timestamp() - start.timestamp() < LONG_EVENT.total_seconds():
        return None
    first, last = start.date(), (end - timedelta(seconds=1)).date()
    if last <= first:
        return None
    rest = icalendar.Event()
    rest.add("UID", f"{event['UID']}-rest")
    rest.add("SUMMARY", event.get("SUMMARY", ""))
    rest.add("DTSTART", first + timedelta(days=1))
    rest.add("DTEND", last + timedelta(days=1))
    return rest


def process_ics(raw_ics: str) -> str:
    """Parses one ICS feed and writes it out again, with each long event's later days added.

    A body that is no calendar raises.
    """
    calendar = icalendar.Calendar.from_ical(raw_ics)
    for event in calendar.events:
        rest = later_days(event)
        if rest is not None:
            calendar.add_component(rest)
    return calendar.to_ical().decode()


def obsidian_deep_link(uri: str) -> str:
    """Return a browser-safe obsidian:// link.

    The obsidian-ical-plugin leaves a literal '&' in folder names (e.g. the
    "10 Tasks & Habits" folder). In an <a href> a browser reads that '&' as a
    query-param separator and drops the rest of the path, opening the wrong note.
    Percent-encode any '&' inside the file value so the path reaches Obsidian intact.
    """
    marker = "&file="
    idx = uri.find(marker)
    if idx == -1:
        return uri
    head, path = uri[: idx + len(marker)], uri[idx + len(marker) :]
    return head + path.replace("&", "%26")


def raw_todo_text(raw_ics: str) -> Iterator[dict[str, str]]:
    """Yields each VTODO's SUMMARY and DESCRIPTION as the feed wrote them, in feed order.

    The values are unfolded but still escaped. icalendar's parsed values are unescaped,
    and re-serialising them escapes a bare ',' or ';' the feed left raw, so only these
    reproduce the text stable_uid has always hashed.
    """
    values: dict[str, str] | None = None
    for line in Contentlines.from_ical(raw_ics):
        if line == "BEGIN:VTODO":
            values = {}
        elif line == "END:VTODO" and values is not None:
            yield values
            values = None
        elif values is not None and (match := RAW_TODO_TEXT_RE.match(line)):
            values.setdefault(match[1], match[2].strip())


def stable_uid(raw_text: dict[str, str]) -> str:
    """Deterministic UID for a VTODO, derived from its note path + summary.

    The obsidian-to-ical-plugin (v2.0.1, what this feed uses) emits a fresh random
    UID every time it regenerates. Homepage's calendar keys each event by (UID, date)
    and MERGES refetched events into existing state without ever clearing it, so a
    task whose UID changed reappears under a new key — i.e. a duplicate — on a soft
    reload (a full page load remounts and clears the state, which is why dupes only
    show up between refreshes). Rewriting the UID to a hash of the note + summary
    (what newer plugin versions do) keeps the key stable so refetches overwrite.

    Takes one raw_todo_text entry, and hashes the summary with its time-block tags removed
    and the note link with its vault= parameter removed. More than one Obsidian install
    pushes the same gist, each under its own vault name, so a hash over the vault gives
    one task a UID per install, and Homepage shows it once per install on the same day.
    """
    summary = TOD_TAG_RE.sub("", raw_text.get("SUMMARY", "")).strip()
    description = VAULT_PARAM_RE.sub("", raw_text.get("DESCRIPTION", ""))
    return hashlib.sha1(f"{description}::{summary}".encode()).hexdigest()


def process_obsidian_ics(raw_ics: str, today: Callable[[], date] = date.today) -> str:
    """Give each Obsidian VTODO a clickable URL, a stable UID and a date, and drop LOCATION.

    The obsidian-to-ical-plugin emits the note's deep link only in DESCRIPTION and as
    a malformed LOCATION (raw ALTREP text) — never as a URL property — and stamps a
    random UID each regeneration. So Homepage renders the task as plain, non-clickable
    text (showing the ALTREP string on hover) and accumulates duplicates as the UID
    churns. Hoist the obsidian:// link into a real URL property (Homepage then wraps
    the row in an <a href>), replace the UID with a stable hash (see stable_uid), and
    remove LOCATION so hover shows the task title instead.

    Time-block tags come off the SUMMARY first, before the UID is hashed: stable_uid
    derives from the summary, so retagging a task would otherwise mint a new UID and
    leave the old row behind as a duplicate.

    Homepage puts a task that has none of DTSTART, DUE and COMPLETED at the minute the page
    loads, so such a task becomes due today, all day.
    """
    calendar = icalendar.Calendar.from_ical(raw_ics)
    todos = calendar.walk("VTODO")
    for todo, raw_text in zip(todos, raw_todo_text(raw_ics), strict=True):
        source = str(todo.get("DESCRIPTION") or todo.get("LOCATION") or "")
        link = OBSIDIAN_URI_RE.search(source)
        if "SUMMARY" in todo:
            todo["SUMMARY"] = icalendar.vText(TOD_TAG_RE.sub("", str(todo["SUMMARY"])))
        if "UID" in todo:
            todo["UID"] = stable_uid(raw_text)
        todo.pop("LOCATION", None)
        if link and "URL" not in todo:
            todo.add("URL", obsidian_deep_link(link.group(0)))
        if not {"DTSTART", "DUE", "COMPLETED"} & set(todo):
            todo.add("DUE", today())
    return calendar.to_ical().decode()


# The cap stops a hostile or broken upstream ballooning the parse past the container's memory limit.
MAX_FEED_BYTES = 10 * 1024 * 1024  # 10 MB


def refresh_feed(
    key: str,
    url: str,
    processor: Callable[[str], str] | None = None,
    get: Callable[..., requests.Response] = requests.get,
    refreshed: dict[str, float] = last_refreshed,
) -> None:
    """Fetches one ICS feed, processes it, and stores the result in cached_ics[key].

    Streams the response under a byte ceiling (MAX_FEED_BYTES) rather than reading an
    unbounded body into memory. Any fetch or parse error is caught and logged; on failure
    cached_ics[key] is left holding its previous value rather than cleared. Only a 200 that
    the processor accepts stamps refreshed[key].

    Args:
        key: The cached_ics dict key this feed's processed output is stored under.
        url: The upstream ICS feed URL to fetch.
        processor: Callable applied to the raw ICS text before caching; defaults to
            process_ics.
        get: The HTTP GET to fetch with; a test passes a fake.
        refreshed: Each feed's time.monotonic() of its last success; a test passes its own.
    """
    if processor is None:
        processor = process_ics
    try:
        # stream=True + a byte ceiling so we never read an unbounded body into memory.
        with get(url, timeout=(10, 30), stream=True) as r:  # 10s connect, 30s read
            if r.status_code == 200:
                chunks, total = [], 0
                for chunk in r.iter_content(chunk_size=65536):
                    total += len(chunk)
                    if total > MAX_FEED_BYTES:
                        raise ValueError(
                            f"feed exceeded {MAX_FEED_BYTES // (1024 * 1024)}MB cap"
                        )
                    chunks.append(chunk)
                text = b"".join(chunks).decode(r.encoding or "utf-8", "replace")
                cached_ics[key] = processor(text)
                refreshed[key] = time.monotonic()
                print(f"Calendar {key} refreshed successfully")
            else:
                print(
                    f"Calendar {key}: failed to fetch, HTTP {r.status_code}",
                    file=sys.stderr,
                )
    except requests.RequestException as e:
        # The message of a requests exception quotes the feed URL, whose path is the secret.
        print(f"Calendar {key}: error fetching — {type(e).__name__}", file=sys.stderr)
    except Exception as e:
        print(
            f"Calendar {key}: error fetching — {type(e).__name__}: {e}", file=sys.stderr
        )


# Each configured feed's key, URL and processor. A feed whose URL is unset is left out.
FEEDS = [
    (k, u, p)
    for k, u, p in [
        ("1", GOOGLE_ICS_URL, process_ics),
        ("2", GOOGLE_ICS_URL_2, process_ics),
        ("3", HOLIDAYS_ICS_URL, process_ics),
        ("4", OBSIDIAN_GIST_URL, process_obsidian_ics),
    ]
    if u
]


def stale_feeds(
    keys: list[str],
    last_refreshed: dict[str, float],
    started: float,
    now: float,
    interval: int,
) -> list[str]:
    """Returns the keys, in order, whose last success is over STALE_AFTER_INTERVALS ago.

    The limit is STALE_AFTER_INTERVALS times interval, in now's units. A key with no successful refresh counts from started, so a pod whose feed is broken from
    its first fetch reads as stale once it has run that long.
    """
    limit = STALE_AFTER_INTERVALS * interval
    return [key for key in keys if now - last_refreshed.get(key, started) > limit]


def refresh_loop(
    refresh: Callable[..., None] = refresh_feed,
    sleep: Callable[[float], None] = time.sleep,
    refreshed: dict[str, float] = last_refreshed,
    feeds: list = FEEDS,
    interval: int = REFRESH_INTERVAL,
) -> None:
    """Refreshes every configured feed in a loop, sleeping REFRESH_INTERVAL between passes.

    Sets initial_fetch_done after the first full pass over all feeds (or immediately when no
    ICS URLs are configured), so callers can wait for it before serving a first request. A
    single feed's error is caught and logged; it never stops the loop or the other feeds.

    A feed that has never loaded is also fetched between passes: after FIRST_RETRY_SECONDS,
    then after twice the last wait, while the wait ends before the next pass. The wait never
    shrinks again, so a dead link gets a few retries and then only the passes.

    Args:
        refresh: Fetches one feed, as refresh_feed does; a test passes a fake.
        sleep: Waits that many seconds; a test passes a fake.
        refreshed: The keys of the feeds that have loaded; a test passes its own.
        feeds: Each feed's key, URL and processor; a test passes its own.
        interval: Seconds between passes; a test passes its own.
    """
    if not feeds:
        print("No ICS URLs configured.")
        initial_fetch_done.set()
        return

    def fetch(due: list) -> None:
        for key, url, processor in due:
            try:
                refresh(key, url, processor)
            except Exception as e:
                print(f"Unexpected error for calendar {key}: {e}")
            sleep(1)  # brief pause between feeds to avoid overwhelming source

    retry_after = FIRST_RETRY_SECONDS
    while True:
        fetch(feeds)
        initial_fetch_done.set()
        print("All feeds done, sleeping until next refresh...")
        left = interval
        while retry_after < left:
            never_loaded = [feed for feed in feeds if feed[0] not in refreshed]
            if not never_loaded:
                break
            sleep(retry_after)
            left -= retry_after
            retry_after *= 2
            fetch(never_loaded)
        sleep(left)


def health_response(
    keys: list[str], refreshed: dict[str, float], started: float, now: float
) -> Response:
    """Returns 200, or 503 naming each stale feed by its route and never by its URL."""
    stale = stale_feeds(keys, refreshed, started, now, REFRESH_INTERVAL)
    if stale:
        names = ", ".join(f"calendar{key}.ics" for key in stale)
        return Response(f"stale: {names}\n", status=503, mimetype="text/plain")
    return Response("ok\n", mimetype="text/plain")


@app.route("/health")
def serve_health() -> Response:
    keys = [key for key, _, _ in FEEDS]
    return health_response(keys, last_refreshed, STARTED, time.monotonic())


@app.route("/calendar1.ics")
def serve_ics_1() -> Response:
    return Response(cached_ics["1"], mimetype="text/calendar")


@app.route("/calendar2.ics")
def serve_ics_2() -> Response:
    return Response(cached_ics["2"], mimetype="text/calendar")


@app.route("/calendar3.ics")
def serve_ics_3() -> Response:
    return Response(cached_ics["3"], mimetype="text/calendar")


@app.route("/calendar4.ics")
def serve_ics_4() -> Response:
    return Response(cached_ics["4"], mimetype="text/calendar")


if __name__ == "__main__":
    t = threading.Thread(target=refresh_loop, daemon=True)
    t.start()
    initial_fetch_done.wait()  # blocks until all feeds have been fetched once
    print("Initial fetch complete, starting Flask...")
    app.run(host="0.0.0.0", port=5000)
