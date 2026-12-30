"""Properties of the archive pruner's `plan` over any mix of protections and ages.

Run: uv run pytest k8s/roles/karakeep/tests/test_archive_pruner_properties.py
"""

from datetime import UTC, datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st

import karakeep_archive_pruner as pruner

NOW = datetime(2026, 10, 12, 12, 0, tzinfo=UTC)
AUTO_TAGS = frozenset({"0-5m", "30m+"})
TAG_NAMES = (*sorted(AUTO_TAGS), "keep", "rust")
SECOND = timedelta(seconds=1)


def stamp(moment):
    return moment.isoformat().replace("+00:00", "Z")


@st.composite
def ages(draw, delete_days):
    edges = [
        timedelta(days=delete_days) + s
        for s in (-SECOND, timedelta(0), SECOND)
        if timedelta(days=delete_days) + s >= timedelta(0)
    ]
    return draw(
        st.one_of(
            st.sampled_from(edges),
            st.timedeltas(min_value=timedelta(0), max_value=timedelta(days=400)),
        )
    )


@st.composite
def worlds(draw):
    """A library of bookmarks, the delete threshold, and the set of highlighted ids."""
    delete_days = draw(st.integers(0, 240))
    ids = draw(st.lists(st.text("abcdef", min_size=1, max_size=4), unique=True))
    bookmarks = [
        {
            "id": bid,
            "title": bid,
            "archived": True,
            "favourited": draw(st.booleans()),
            "note": draw(st.one_of(st.none(), st.just(" \n\t"), st.text(max_size=3))),
            "modifiedAt": stamp(NOW - draw(ages(delete_days))),
            "tags": draw(
                st.lists(
                    st.fixed_dictionaries(
                        {
                            "name": st.sampled_from(TAG_NAMES),
                            "attachedBy": st.sampled_from(("ai", "human", None)),
                        }
                    ),
                    max_size=3,
                )
            ),
        }
        for bid in ids
    ]
    highlighted = draw(st.sets(st.sampled_from(ids))) if ids else set()
    return bookmarks, delete_days, highlighted


def protected(b, highlighted):
    return (
        b["favourited"]
        or bool((b["note"] or "").strip())
        or any(
            t["attachedBy"] != "ai" and t["name"] not in AUTO_TAGS for t in b["tags"]
        )
        or b["id"] in highlighted
    )


def due(b, now, days):
    return now - pruner.parse_ts(b["modifiedAt"]) >= timedelta(days=days)


@given(worlds())
def test_the_deletes_are_exactly_the_due_bookmarks_no_protection_covers(world):
    bookmarks, delete_days, highlighted = world
    deletions, _ = pruner.plan(
        bookmarks, NOW, delete_days, AUTO_TAGS, highlighted.__contains__
    )
    expected = [
        b["id"]
        for b in bookmarks
        if due(b, NOW, delete_days) and not protected(b, highlighted)
    ]
    assert sorted(d.bookmark_id for d in deletions) == sorted(expected)
