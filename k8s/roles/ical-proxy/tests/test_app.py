"""Unit tests for the ical-proxy feed transforms in ical_proxy.py.

Run: uv run pytest k8s/roles/ical-proxy/tests
(or `uv run pytest` for the whole repo suite).

The obsidian-ical-plugin ships tasks as VTODOs whose only deep link lives in
DESCRIPTION / a malformed LOCATION, never a URL property — so Homepage renders
them as plain, non-clickable text. process_obsidian_ics hoists that link into a
real URL property (which Homepage turns into an <a href>) and cleans up the row.
"""

import importlib.util
import io
from datetime import date

import icalendar
import pytest

import ical_proxy as app
from _k8s_render import rendered_role_docs

CRLF = "\r\n"

OBS = "obsidian://open?vault=My_Vault&file=10%20Tasks%20&%20Habits/Source.md"
OBS_ENCODED = "obsidian://open?vault=My_Vault&file=10%20Tasks%20%26%20Habits/Source.md"


def _todo(
    summary, description, location=None, uid="test-uid", when="DUE;VALUE=DATE:20260719"
):
    lines = [
        "BEGIN:VTODO",
        f"UID:{uid}",
        f"SUMMARY:{summary}",
        "DTSTAMP:20260719T000000",
    ]
    if location is not None:
        lines.append(f"LOCATION:{location}")
    lines += [
        *([when] if when else []),
        "STATUS:NEEDS-ACTION",
        f"DESCRIPTION:{description}",
        "END:VTODO",
    ]
    return CRLF.join(lines)


def _calendar(*todos):
    return CRLF.join(["BEGIN:VCALENDAR", "VERSION:2.0", *todos, "END:VCALENDAR"]) + CRLF


def _todos(feed):
    return icalendar.Calendar.from_ical(feed).walk("VTODO")


def _only_todo(feed):
    (todo,) = _todos(feed)
    return todo


def _uid(*args, **kwargs) -> str:
    feed = app.process_obsidian_ics(_calendar(_todo(*args, **kwargs)))
    return str(_only_todo(feed)["UID"])


def test_adds_url_property_from_description():
    out = app.process_obsidian_ics(
        _calendar(_todo("🔲 Shave", OBS, location=f'ALTREP="{OBS}":{OBS}'))
    )
    assert str(_only_todo(out)["URL"]) == OBS_ENCODED


def test_uid_is_stable_across_regenerations_and_a_new_time_of_day_tag():
    # Homepage merges refetched events without clearing state, so a changed UID leaves a duplicate.
    # The plugin stamps a fresh random UID each regeneration.
    first = _uid("🔲 Shave", OBS, uid="random-aaaa")
    assert first == _uid("🔲 Shave", OBS, uid="random-bbbb")
    assert first not in ("random-aaaa", "random-bbbb")
    assert _uid("🔲 Clean Retainer #tod/morning", OBS) == _uid(
        "🔲 Clean Retainer #tod/evening", OBS
    )


def test_uid_differs_for_different_tasks():
    shave = _uid("🔲 Shave", OBS)
    assert shave != _uid("🔲 Mow lawn", OBS)
    assert shave != _uid("🔲 Shave", OBS.replace("Source.md", "Habits.md"))


@pytest.mark.parametrize(
    ("when", "due"),
    [
        pytest.param(None, date(2026, 12, 26), id="undated is due today"),
        pytest.param("DUE;VALUE=DATE:20260719", date(2026, 7, 19), id="due keeps it"),
        pytest.param("DTSTART;VALUE=DATE:20260719", None, id="a start date is a date"),
        pytest.param("COMPLETED:20260719T120000Z", None, id="completed stays past"),
    ],
)
def test_only_a_task_with_no_date_becomes_due_today(when, due):
    out = app.process_obsidian_ics(
        _calendar(_todo("Shave", OBS, when=when)), today=lambda: date(2026, 12, 26)
    )
    assert _only_todo(out).decoded("DUE", None) == due


def _event(*lines):
    return CRLF.join(["BEGIN:VEVENT", *lines, "END:VEVENT"])


def _events(feed):
    return icalendar.Calendar.from_ical(feed).walk("VEVENT")


def _rrule(event) -> icalendar.vRecur:
    rule = event["RRULE"]
    assert isinstance(rule, icalendar.vRecur)
    return rule


def test_an_override_of_the_first_occurrence_keeps_the_master():
    feed = _calendar(
        _event(
            "UID:s",
            "DTSTART;TZID=America/New_York:20260201T090000",
            "RRULE:FREQ=DAILY;COUNT=3",
            "SUMMARY:x",
        ),
        _event(
            "UID:s",
            "RECURRENCE-ID;TZID=America/New_York:20260201T090000",
            "DTSTART;TZID=America/New_York:20260201T110000",
            "SUMMARY:x",
        ),
    )
    kept = [
        (str(e["UID"]), "RECURRENCE-ID" in e) for e in _events(app.process_ics(feed))
    ]
    assert kept == [("s", False), ("s", True)]


def test_the_earlier_of_two_matching_series_ends_the_day_before_the_later_starts():
    feed = _calendar(
        _event(
            "UID:new",
            "DTSTART;VALUE=DATE:20260301",
            "RRULE:FREQ=WEEKLY;BYDAY=TU",
            "SUMMARY:Gym",
        ),
        _event(
            "UID:old",
            "DTSTART;VALUE=DATE:20250101",
            "RRULE:FREQ=WEEKLY;BYDAY=TU",
            "SUMMARY:Gym",
        ),
    )
    rules = {str(e["UID"]): _rrule(e) for e in _events(app.process_ics(feed))}
    assert rules["old"]["UNTIL"] == [date(2026, 2, 28)]
    assert "UNTIL" not in rules["new"]


def test_a_folded_rrule_keeps_every_part_when_capped():
    folded = ("RRULE:FREQ=WEEKLY;BYDAY=TU,TH;INTER", " VAL=2;WKST=SU")
    feed = _calendar(
        _event("UID:old", "DTSTART;VALUE=DATE:20250101", *folded, "SUMMARY:Gym"),
        _event("UID:new", "DTSTART;VALUE=DATE:20260301", *folded, "SUMMARY:Gym"),
    )
    rules = {str(e["UID"]): _rrule(e) for e in _events(app.process_ics(feed))}
    assert rules["old"]["INTERVAL"] == [2]
    assert rules["old"]["UNTIL"] == [date(2026, 2, 28)]


def test_series_with_different_rules_are_not_capped():
    feed = _calendar(
        _event(
            "UID:a",
            "DTSTART;VALUE=DATE:20250101",
            "RRULE:FREQ=WEEKLY;BYDAY=TU",
            "SUMMARY:Gym",
        ),
        _event(
            "UID:b",
            "DTSTART;VALUE=DATE:20260301",
            "RRULE:FREQ=WEEKLY;BYDAY=TH",
            "SUMMARY:Gym",
        ),
    )
    assert all("UNTIL" not in _rrule(e) for e in _events(app.process_ics(feed)))


def test_a_fetch_error_logs_the_feed_key_and_never_its_url(capsys):
    url = "https://calendar.example/private-abc123/basic.ics"

    def fail(*_args, **_kwargs):
        raise app.requests.ConnectionError(f"Max retries exceeded with url: {url}")

    app.refresh_feed("1", url, get=fail)
    err = capsys.readouterr().err
    assert "Calendar 1: error fetching — ConnectionError" in err
    assert "private-abc123" not in err


def _get(status_code, body=b""):
    def get(*_args, **_kwargs):
        response = app.requests.Response()
        response.status_code = status_code
        response.encoding = "utf-8"
        response.raw = io.BytesIO(body)
        return response

    return get


def test_a_processed_200_stamps_the_feed_refreshed():
    refreshed = {}
    app.refresh_feed(
        "1", "https://x/a.ics", str.upper, _get(200, b"ok"), refreshed=refreshed
    )
    assert "1" in refreshed


@pytest.mark.parametrize(
    ("status_code", "processor"),
    [(404, str.upper), (200, lambda _text: 1 / 0)],
    ids=["non-200", "processor-raises"],
)
def test_a_failed_refresh_leaves_the_stamp_alone(status_code, processor):
    refreshed = {"1": 5.0}
    app.refresh_feed(
        "1", "https://x/a.ics", processor, _get(status_code), refreshed=refreshed
    )
    assert refreshed == {"1": 5.0}


def _past_the_limit():
    return app.STALE_AFTER_INTERVALS * app.REFRESH_INTERVAL + 100.0


def test_health_is_200_while_every_feed_is_fresh():
    now = _past_the_limit()
    response = app.health_response(["1", "2"], {"1": now - 10, "2": now - 10}, 0.0, now)
    assert response.status_code == 200


def test_health_is_503_naming_the_stale_feed_by_its_route():
    now = _past_the_limit()
    response = app.health_response(["1", "2"], {"1": now - 10, "2": 50.0}, 0.0, now)
    assert response.status_code == 503
    assert response.get_data(as_text=True) == "stale: calendar2.ics\n"


class _Enough(Exception):
    pass


def test_only_a_feed_that_never_loaded_is_retried_with_growing_waits():
    feeds = [("1", "a", None), ("2", "b", None)]
    fetched, waits, refreshed = [], [], {}

    def refresh(key, url, processor):
        fetched.append(key)
        if key == "1":
            refreshed[key] = 1.0

    def sleep(seconds):
        if seconds != 1:  # the pause between two feeds
            waits.append(seconds)
        if len(waits) == 7:
            raise _Enough

    with pytest.raises(_Enough):
        app.refresh_loop(refresh, sleep, refreshed, feeds, 900)

    # Feed 2 never loads: four waits fill the first interval, one retry falls in the second,
    # and after that only the passes fetch it.
    assert waits == [60, 120, 240, 480, 480, 420, 900]
    assert fetched.count("1") == 3
    assert fetched.count("2") == 7


def test_the_log_is_not_held_in_a_buffer():
    [deployment] = [
        doc
        for _role, _tpl, doc in rendered_role_docs("ical-proxy")
        if doc["kind"] == "Deployment"
    ]
    [container] = deployment["spec"]["template"]["spec"]["containers"]
    env = {item["name"]: item.get("value") for item in container["env"]}
    assert env["PYTHONUNBUFFERED"] == "1"


def test_the_holidays_address_the_deployment_sets_is_served_at_calendar3(monkeypatch):
    [deployment] = [
        doc
        for _role, _tpl, doc in rendered_role_docs("ical-proxy")
        if doc["kind"] == "Deployment"
    ]
    [container] = deployment["spec"]["template"]["spec"]["containers"]
    env = {item["name"]: item.get("value") for item in container["env"]}
    monkeypatch.setenv("HOLIDAYS_ICS_URL", env["HOLIDAYS_ICS_URL"])
    # A second copy of the app, because FEEDS is read from the environment at import.
    spec = importlib.util.spec_from_file_location("ical_proxy_holidays", app.__file__)
    assert spec and spec.loader
    fresh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fresh)

    [(key, url, processor)] = [feed for feed in fresh.FEEDS if feed[0] == "3"]
    feed = _calendar(_event("UID:h", "DTSTART;VALUE=DATE:20270101", "SUMMARY:New Year"))
    fresh.refresh_feed(key, url, processor, get=_get(200, feed.encode()))

    assert url.endswith("/public/basic.ics")
    body = fresh.app.test_client().get("/calendar3.ics").get_data(as_text=True)
    assert "SUMMARY:New Year" in body
