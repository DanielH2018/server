"""Tag every unarchived Karakeep link and text bookmark with its time to read, by the REST API.

The tag names a slot of reading time, from the words of the stored page or note at 200 words a
minute, and a bookmark with no stored text gets none. Each run reads every unarchived bookmark
and corrects the ones whose time tags differ, so a page that karakeep crawled again moves to its
new slot. An archived bookmark keeps its tags, because every reading-time list leaves it out. A
bookmark of another type is left alone.

The run reads every page before it changes anything, and changes nothing when the pages do not
hold as many bookmarks as `users/me/stats` counts as unarchived.

A tag is attached as `human`, so the archive pruner lists the slots as automatic
(`karakeep_k8s_pruner_auto_tags` in the role's defaults).

Stdlib only. `bookmarks_api` and `flux_job_connect` ship beside it in the ConfigMap. A hand run
sets `PYTHONPATH=scripts/renderer/job_files` for the second.
"""

import argparse
import http.client
import logging
import os
import sys
from html.parser import HTMLParser
from typing import override

from bookmarks_api import Api, Opener
from flux_job_connect import open_url

WORDS_PER_MINUTE = 200
# Each slot and the most minutes it holds; a longer read is LONGEST_SLOT.
SLOTS = (("0-5m", 5), ("5-10m", 10), ("10-15m", 15), ("15-30m", 30))
LONGEST_SLOT = "30m+"
# `0-1m` and `1-5m` are slots no run attaches, so a bookmark that carries one has it replaced.
TIME_TAGS = ("0-1m", "1-5m", *(tag for tag, _ in SLOTS), LONGEST_SLOT)
PAGE_SIZE = 100
CONNECT_BUDGET_SECONDS = 60
# Text inside these is not read.
UNREAD_ELEMENTS = frozenset({"script", "style", "template", "rt", "rp"})
# These take no end tag, so they hold no text.
VOID_ELEMENTS = frozenset(
    "area base br col embed hr img input link meta source track wbr".split()
)
# What a request raises when karakeep refuses it, drops it or answers with no JSON.
REQUEST_ERRORS = (OSError, http.client.HTTPException, ValueError)

log = logging.getLogger("time-tagger")


class _Text(HTMLParser):
    """Collects the text of a page, without the markup and without `UNREAD_ELEMENTS`."""

    def __init__(self) -> None:
        super().__init__()
        self.open: list[str] = []
        self.parts: list[str] = []

    @override
    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag not in VOID_ELEMENTS:
            self.open.append(tag)

    @override
    def handle_endtag(self, tag: str) -> None:
        for depth in reversed(range(len(self.open))):
            if self.open[depth] == tag:
                del self.open[depth:]
                return

    @override
    def handle_data(self, data: str) -> None:
        if UNREAD_ELEMENTS.isdisjoint(self.open):
            self.parts.append(data)


def slot(content: str) -> str | None:
    """The time tag of `content`, which is HTML or plain text; None when it holds no word.

    A tag boundary adds no space, so the words on both sides of one count as one.
    """
    parser = _Text()
    parser.feed(content)
    parser.close()
    words = len("".join(parser.parts).split())
    if not words:
        return None
    minutes = words / WORDS_PER_MINUTE
    return next((tag for tag, most in SLOTS if minutes <= most), LONGEST_SLOT)


def read_library(api: Api) -> tuple[list[tuple[str, list[str], list[str]]], int]:
    """Read every unarchived bookmark.

    Returns:
        Each link or text bookmark as (id, the time tags it should have, the time tags it
        has), and the number of bookmarks of other types.

    Raises:
        RuntimeError: The pages did not hold as many bookmarks as karakeep counts.
    """
    stats = api.request("GET", "users/me/stats")
    count = stats["numBookmarks"] - stats["numArchived"]
    readable, others, cursor = [], 0, None
    while True:
        params = {"limit": PAGE_SIZE, "includeContent": "true", "archived": "false"}
        if cursor:
            params["cursor"] = cursor
        page = api.request("GET", "bookmarks", params)
        for bookmark in page["bookmarks"]:
            content = bookmark["content"]
            field = {"link": "htmlContent", "text": "text"}.get(content["type"])
            if field is None:
                others += 1
                continue
            has = [t["name"] for t in bookmark["tags"] if t["name"] in TIME_TAGS]
            tag = slot(content.get(field) or "")
            readable.append((bookmark["id"], [tag] if tag else [], has))
        cursor = page.get("nextCursor")
        if not cursor:
            break
    if len(readable) + others != count:
        read = len(readable) + others
        raise RuntimeError(f"read {read} of {count} unarchived bookmarks")
    return readable, others


def retag(api: Api, bookmark_id: str, want: list[str], has: list[str]) -> None:
    """Replace the time tags `has` on one bookmark with `want`; an empty list is none."""
    path = f"bookmarks/{bookmark_id}/tags"
    if has:
        api.request("DELETE", path, body=_tags(has))
    if want:
        api.request("POST", path, body=_tags(want))


def _tags(names: list[str]) -> dict:
    return {"tags": [{"tagName": name, "attachedBy": "human"} for name in names]}


def main(argv: list[str] | None = None, *, opener: Opener = open_url) -> int:
    """Run once. 1 when the library could not be read; a refused tag write is only counted."""
    argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0]).parse_args(argv)
    logging.basicConfig(
        stream=sys.stderr,
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    api = Api(
        os.environ["KARAKEEP_API_URL"],
        os.environ["KARAKEEP_API_KEY"],
        CONNECT_BUDGET_SECONDS,
        opener,
    )
    try:
        readable, others = read_library(api)
    except (*REQUEST_ERRORS, KeyError, RuntimeError) as error:
        log.error("Failed to read the library: %r", error)
        return 1
    errors = 0
    for bookmark_id, want, has in readable:
        if has == want:
            continue
        try:
            retag(api, bookmark_id, want, has)
        except REQUEST_ERRORS as error:
            log.error("Failed to tag bookmark %s: %r", bookmark_id, error)
            errors += 1
        else:
            log.info("Tagged bookmark %s %s, was %s", bookmark_id, want, has)
    log.info(
        "Processing complete. Processed: %d, Skipped (type): %d, Errors: %d",
        len(readable),
        others,
        errors,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
