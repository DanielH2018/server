#!/usr/bin/env python3
"""A credential in a homepage widget URL ends up in the pod log, and from there in Loki.

Homepage's widget proxies log the FULL request URL on every non-2xx response — `logger.error(
"HTTP Error %d calling %s", status, url.toString())` in each `proxy.js`. A widget whose URL
carries its credential as a query parameter therefore publishes that credential on the target's
next outage, to the pod log, to Loki, and to any transcript that reads either. Jellyfin's v1
widget mappings are `emby/Sessions?api_key={key}`, which would leak `jellyfin_api_key` on every
failed refresh.

The rule this pins: a widget's credential goes in `key:`, which the proxy turns into a header,
never into the `url:`. A re-added jellyfin widget must set `version: 2` for the same reason —
`SessionsV2`/`CountV2` carry no `api_key` and the proxy authenticates with
`Authorization: MediaBrowser Token=...` instead.

Not a jellyfin-shaped guard on purpose: "no jellyfin widget without `version: 2`" iterates an
empty set today, since the tile is dropped, and would pass forever.

Reads the RENDERED `services.yaml` out of homepage's config Secret (`_homepage_config`) rather
than scanning `services.yaml.j2` for `url:` lines. The rendered file is ordinary YAML, so every
`url` at any depth is reachable by walking the parsed document — including the calendar widget's
`integrations[].url`, which a line scan found only because it happened to spell the key the same
way. A secret interpolated into a URL renders as a placeholder here, and the check is on the
PARAMETER NAME rather than its value, so `?api_key={{ jellyfin_api_key }}` is still caught: it
renders as `?api_key=<placeholder>`. What neither form can see is a credential carried inside a
secret's own value, because that value is not in the repo.

`CONFIG_SECRETS` lists every secret the config files may name. A tile whose numbers an
exporter has reads Prometheus and names none.

Run: uv run pytest tests/services/homepage/test_homepage_widget_urls_carry_no_credentials.py
"""

import re

from _homepage_config import CONFIG_SECRET, config_urls, namespace
from _k8s_render import render_texts
from lib import secret_store
from renderer.renderer_lib.placeholders import placeholder_vars, sentinel

# `?query=` (the Headlamp tile's PromQL) is not a credential name and must stay unflagged.
CREDENTIAL_PARAM = re.compile(
    r"[?&](api_?key|apikey|token|access_token|password|passwd|secret|auth)=", re.I
)


def known_urls() -> frozenset[str]:
    """Non-vacuity: URLs the census must keep finding, at their RENDERED values.

    A reshaped tile list would otherwise leave the census empty, and an `all()` over nothing
    passes. The hostname's domain and namespace come from the render context rather than being
    written out, so a member breaks when the TILE changes and not when the harness's stub
    inventory does — the service name and port are the part this is pinning.
    """
    return frozenset(
        {
            f"http://karma.{namespace()}.svc.cluster.local:8080/alerts.json",
            f"http://ical-proxy.{namespace()}.svc.cluster.local:5000/calendar1.ics",
        }
    )


def urls_carrying_credentials(urls: set[str]) -> set[str]:
    """The URLs that would publish a credential into the pod log on a widget error."""
    return {u for u in urls if CREDENTIAL_PARAM.search(u)}


def test_no_widget_url_carries_a_credential_in_its_query_string():
    """The accepting half, against the real render."""
    assert urls_carrying_credentials(config_urls()) == set()


def test_the_census_still_finds_the_urls_it_is_meant_to_cover():
    """Non-vacuity. The test above passes on an empty census."""
    assert known_urls() <= config_urls()


def test_a_url_carrying_an_api_key_is_flagged():
    """The rejecting half. A pattern that matched nothing would pass both tests above."""
    leaky = "https://jellyfin.local.example.com/emby/Sessions?api_key=abc123"
    assert urls_carrying_credentials({leaky}) == {leaky}


CONFIG_SECRETS = frozenset(
    {
        "calendar_3",
        "freshrss_password",
        "freshrss_username",
        "homepage_ha_token",
        "karakeep_homepage_api_key",
        "peanut_password",
        "peanut_username",
        "speedtest_api_token",
        "weather_api_key",
    }
)


def secrets_named(text: str) -> set[str]:
    """The secrets whose sentinel `text` holds."""
    return {key for key in secret_store.names() if sentinel(key) in text}


def test_the_config_files_name_only_the_listed_secrets():
    rendered = render_texts(
        placeholder_vars(secret_store.names()), only=frozenset({"homepage"})
    )
    config = "".join(text for _role, name, text in rendered if name == CONFIG_SECRET)
    assert secrets_named(config) == CONFIG_SECRETS


def test_an_unlisted_secret_is_flagged():
    text = f"key: {sentinel('sonarr_api_key')}\nkey: {sentinel('weather_api_key')}"
    assert secrets_named(text) - CONFIG_SECRETS == {"sonarr_api_key"}
