"""Soularr's search settings in the `slskd-soularr` Secret's config.ini."""

import configparser

from _helpers import K8S_ROLES
from lib import yaml_fast
from lib.json_types import as_object
from lib.guard_jinja_env import register_ansible_filters
from lib.k8s_roles import k8s_entries

from lib.k8s_yaml import install_lookup
from lib.render_context import render_context
from lib.render_guard import make_env
from lib.repo_paths import SHARED_TPL

ROLE = K8S_ROLES / "slskd"


def _search_settings() -> configparser.SectionProxy:
    ctx = render_context(
        ROLE,
        overrides={"container_item": k8s_entries()["slskd"]},
        strict=True,
    )
    env = make_env([ROLE / "templates", SHARED_TPL])
    install_lookup(env, ctx)
    register_ansible_filters(env)
    secrets: list[dict] = [
        as_object(d, "secret-soularr.yaml")
        for d in yaml_fast.safe_load_all(
            env.get_template("secret-soularr.yaml.j2").render(**ctx)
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
