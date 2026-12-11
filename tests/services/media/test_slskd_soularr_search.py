"""Soularr's search settings in the `slskd-soularr` Secret's config.ini."""

import configparser

from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object


def _search_settings() -> configparser.SectionProxy:
    secrets: list[dict] = [
        as_object(d, "secret-soularr.yaml")
        for d in yaml_fast.safe_load_all(
            render_role_template("slskd", "secret-soularr.yaml")
        )
        if d
    ]
    [secret] = secrets
    config = configparser.ConfigParser()
    config.read_string(secret["stringData"]["config.ini"])
    return config["Search Settings"]


def test_soularr_searches_artist_and_title_without_the_compilation_artist():
    search = _search_settings()
    assert search.getboolean("album_prepend_artist")
    assert "Various Artists" in search["search_blacklist"].split(",")


def test_soularr_searches_cutoff_unmet_albums_as_well_as_missing_ones():
    assert _search_settings()["search_source"] == "all"
