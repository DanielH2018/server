"""`probe.py arr`: credential-bearing field values are redacted before they are printed.

The subcommand is read-only against the *arr app, which says nothing about what it does to
the transcript. A Discord Connect notification's `webHookUrl` is a live credential and the
*arr API labels it `privacy: normal`, so the API's own label cannot carry this on its own.

Every rule here is a `..._is_redacted` / `..._is_printed` pair: a rule that silently stopped
matching, and one that started matching everything, both fail their own test.
"""

import pytest

from diagnostics.probe_lib import arr
from lib.json_types import JsonObject, JsonValue, as_object_list


DOWNLOADCLIENT: JsonValue = [
    {
        "id": 1,
        "name": "qBittorrent",
        "fields": [
            {"name": "host", "value": "qbittorrent", "privacy": "normal"},
            {"name": "port", "value": 8080, "privacy": "normal"},
            {"name": "username", "value": "admin", "privacy": "userName"},
            {"name": "password", "value": "hunter2", "privacy": "password"},
        ],
    }
]

INDEXER: JsonValue = [
    {
        "id": 3,
        "name": "Some Indexer",
        "fields": [
            {"name": "baseUrl", "value": "https://indexer.test", "privacy": "normal"},
            {"name": "apiKey", "value": "INDEXER-API-KEY", "privacy": "apiKey"},
        ],
    }
]

IMPORTLIST: JsonValue = [
    {
        "id": 2,
        "name": "Trakt list",
        "fields": [
            {"name": "listName", "value": "watchlist", "privacy": "normal"},
            {"name": "authUser", "value": "daniel", "privacy": "normal"},
            {"name": "accessToken", "value": "TRAKT-ACCESS-TOKEN", "privacy": "normal"},
        ],
    }
]


def _field(payload: JsonValue, name) -> JsonObject:
    first = as_object_list(payload, "payload")[0]
    fields = as_object_list(first["fields"], "fields")
    return next(f for f in fields if f["name"] == name)


@pytest.mark.parametrize(
    ("payload", "field_name"),
    [
        (DOWNLOADCLIENT, "password"),
        # The API's privacy label alone marks this one: `username` matches no name rule.
        (DOWNLOADCLIENT, "username"),
        (INDEXER, "apiKey"),
        (IMPORTLIST, "accessToken"),
    ],
)
def test_credential_field_is_redacted(payload, field_name):
    assert _field(arr.redact_arr_payload(payload), field_name)["value"] == arr.REDACTED


@pytest.mark.parametrize(
    ("payload", "field_name", "expected"),
    [
        (DOWNLOADCLIENT, "host", "qbittorrent"),
        (DOWNLOADCLIENT, "port", 8080),
        (INDEXER, "baseUrl", "https://indexer.test"),
        (IMPORTLIST, "listName", "watchlist"),
    ],
)
def test_ordinary_field_is_printed(payload, field_name, expected):
    assert _field(arr.redact_arr_payload(payload), field_name)["value"] == expected


# The wiring: what reaches stdout


def test_a_non_json_body_prints_without_its_credential_and_fails():
    text, rc = arr.format_arr_response("GET /api/v1/x?apikey=TOP-SECRET failed\n")
    assert rc == 1
    assert text == f"GET /api/v1/x?apikey={arr.REDACTED} failed\n"


# A credential inside a value, as in the downloadUrl of a Radarr `grabbed` record: a Prowlarr proxy
# URL carrying Prowlarr's API key, under a key no name rule matches. `{}` marks the credential.
GRAB_URL = "http://prowlarr:9696/7/download?apikey={}&link=TGluaw&file=Movie"
# Indexer and tracker URLs name the credential in ways the field-name list never sees.
PARAMS = ("apikey", "apiKey", "token", "passkey")
TRACKER_PARAMS = ("api_key", "key", "rsskey", "torrent_pass")
# A URL carried as another URL's `link=` value: `%3F` and `%26` separate and `%3D` assigns, in
# either hex case.
OUTER = "http://prowlarr:9696/7/download?link=https%3A%2F%2Findexer.test%2Fdl"
URLS = {
    "prowlarr-download": ("downloadUrl", GRAB_URL),
    "free-text": ("message", f"Couldn't fetch {GRAB_URL}: 502"),
    **{
        param: ("downloadUrl", f"https://tracker.test/dl?id=9&{param}={{}}&name=x")
        for param in (*PARAMS, *TRACKER_PARAMS)
    },
    "nested-last": ("downloadUrl", f"{OUTER}%3Fid%3D1%26apikey%3D{{}}"),
    "nested-last-lower-hex": ("downloadUrl", f"{OUTER}%3fid%3d1%26apikey%3d{{}}"),
    "nested-first": ("downloadUrl", f"{OUTER}%3Fapikey%3D{{}}%26id%3D1"),
    "nested-alone-lower-hex": ("downloadUrl", f"{OUTER}%3fapikey%3d{{}}"),
    "nested-middle": (
        "downloadUrl",
        f"{OUTER}%3Fid%3D1%26apikey%3D{{}}%26file%3DMovie",
    ),
}


@pytest.mark.parametrize(("key", "text"), URLS.values(), ids=URLS)
def test_only_the_credential_in_a_url_is_redacted(key: str, text: str):
    def page(credential: str) -> JsonValue:
        return {"records": [{"id": 41, "data": {key: text.format(credential)}}]}

    assert arr.redact_arr_payload(page("S3CR3T-VALUE")) == page(arr.REDACTED)
