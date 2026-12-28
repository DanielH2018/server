"""The icon-only link tiles keep a name: for a screen reader everywhere, and on screen on a phone.

A `display: none` name is one a screen reader skips, which leaves the tile's link unnamed.

Run: uv run pytest tests/services/homepage/test_homepage_link_tiles_keep_their_names.py
"""

import re

from _homepage_config import config_files

NAME = "#my-calendar ~ li.service .service-name"
PHONE = "@media (max-width: 767.98px) {"


def _declarations(css: str) -> dict[str, str]:
    """property -> value for the link tiles' name, over every rule in `css`."""
    found: dict[str, str] = {}
    for body in re.findall(rf"{re.escape(NAME)} \{{([^}}]*)\}}", css):
        for line in body.split(";"):
            prop, _, value = line.partition(":")
            if value:
                found[prop.strip()] = value.strip()
    return found


def _stylesheet() -> str:
    return re.sub(r"/\*.*?\*/", "", config_files()["custom.css"], flags=re.DOTALL)


def test_a_screen_reader_still_reads_a_link_tiles_name():
    wide = _declarations(_stylesheet().split(PHONE)[0])

    assert wide["clip-path"] == "inset(50%)"
    assert wide.get("display") != "none"


def test_a_phone_shows_a_link_tiles_name():
    phone = _declarations(_stylesheet().split(PHONE, 1)[1])

    assert phone["position"] == "static"
    assert phone["clip-path"] == "none"
