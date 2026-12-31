"""The reading-time tagger's rules, driven through main() against a recording fake of the REST API.

Run: uv run pytest k8s/roles/karakeep/tests/test_time_tagger.py
"""

import io
import json
import urllib.error
import urllib.parse
from contextlib import contextmanager

import pytest

import karakeep_time_tagger as tagger


def words(count):
    return " ".join(["word"] * count)


def link(bid, html, *tags):
    return {
        "id": bid,
        "content": {"type": "link", "htmlContent": html},
        "tags": [{"name": name} for name in tags],
    }


ARCHIVED = 5


class FakeKarakeep:
    """Serves the unarchived bookmarks one per page and records every tag write."""

    def __init__(self, bookmarks, count=None, refused=()):
        self.bookmarks = bookmarks
        self.count = len(bookmarks) if count is None else count
        self.refused = set(refused)
        self.writes = []

    @contextmanager
    def __call__(self, req, timeout, retry_seconds):
        url = urllib.parse.urlparse(req.full_url)
        path = url.path.removeprefix("/api/v1/")
        if path == "users/me/stats":
            body = {"numBookmarks": self.count + ARCHIVED, "numArchived": ARCHIVED}
        elif path == "bookmarks":
            query = urllib.parse.parse_qs(url.query)
            assert query["includeContent"] == ["true"]
            assert query["archived"] == ["false"]
            at = int(query.get("cursor", ["0"])[0])
            last = at + 1 >= len(self.bookmarks)
            body = {
                "bookmarks": self.bookmarks[at : at + 1],
                "nextCursor": None if last else str(at + 1),
            }
        else:
            bid = path.split("/")[1]
            if bid in self.refused:
                raise urllib.error.URLError("refused")
            tags = json.loads(req.data)["tags"]
            assert {t["attachedBy"] for t in tags} == {"human"}
            self.writes.append((req.get_method(), bid, [t["tagName"] for t in tags]))
            body = {}
        yield io.BytesIO(json.dumps(body).encode())


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("KARAKEEP_API_URL", "http://karakeep:3000/api/v1")
    monkeypatch.setenv("KARAKEEP_API_KEY", "k")


@pytest.mark.parametrize(
    ("count", "tag"),
    [
        (0, None),
        (1, "0-5m"),
        (1000, "0-5m"),
        (1001, "5-10m"),
        (2000, "5-10m"),
        (2001, "10-15m"),
        (3000, "10-15m"),
        (3001, "15-30m"),
        (6000, "15-30m"),
        (6001, "30m+"),
    ],
)
def test_the_slot_follows_the_word_count(count, tag):
    assert tagger.slot(words(count)) == tag


@pytest.mark.parametrize(
    "unread",
    [
        "<script>{}</script>",
        "<template><p>{}</p></template>",
        "<ruby>k<rt>{}</ruby>",
    ],
)
def test_markup_and_hidden_text_are_not_counted(unread):
    page = f"<p>{words(10)} </p>" + unread.format(words(2000)) + "<p>end</p>"
    assert tagger.slot(page) == "0-5m"


def test_a_run_writes_only_the_bookmarks_whose_time_tags_differ():
    api = FakeKarakeep(
        [
            link("right", words(10), "0-5m", "rust"),
            link("moved", words(1500), "0-5m"),
            link("two", words(10), "0-1m", "0-5m"),
            link("blank", "<p> </p>", "0-5m"),
            link("blocked", None),
            {"id": "new", "content": {"type": "text", "text": "a note"}, "tags": []},
            {"id": "pdf", "content": {"type": "asset"}, "tags": []},
        ]
    )
    assert tagger.main([], opener=api) == 0
    assert api.writes == [
        ("DELETE", "moved", ["0-5m"]),
        ("POST", "moved", ["5-10m"]),
        ("DELETE", "two", ["0-1m", "0-5m"]),
        ("POST", "two", ["0-5m"]),
        ("DELETE", "blank", ["0-5m"]),
        ("POST", "new", ["0-5m"]),
    ]


def test_a_library_read_short_of_its_count_is_left_alone(caplog):
    api = FakeKarakeep([link("a", "x")], count=2)
    assert tagger.main([], opener=api) == 1
    assert api.writes == []
    assert "read 1 of 2 unarchived bookmarks" in caplog.text


def test_a_refused_write_is_counted_and_the_run_goes_on(caplog):
    caplog.set_level("INFO")
    api = FakeKarakeep([link("a", "x"), link("b", "x")], refused=("a",))
    assert tagger.main([], opener=api) == 0
    assert api.writes == [("POST", "b", ["0-5m"])]
    assert "Processed: 2, Skipped (type): 0, Errors: 1" in caplog.text
