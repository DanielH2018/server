"""Soularr's config.ini, as the slskd role renders it."""

import configparser

from _helpers import K8S_ROLES
from lib.render_context import render_context
from lib.guard_jinja_env import register_ansible_filters
from lib.k8s_roles import k8s_entries
from lib.k8s_yaml import make_lookup
from lib.render_guard import make_env
from lib.repo_paths import SHARED_TPL

ROLE = K8S_ROLES / "slskd"


def _soularr_ini() -> configparser.ConfigParser:
    ctx = render_context(
        ROLE,
        overrides={"container_item": k8s_entries()["slskd"]},
        strict=False,
    )
    env = make_env([ROLE / "templates", SHARED_TPL])
    env.globals["lookup"] = make_lookup(ctx)
    register_ansible_filters(env)
    ini = configparser.ConfigParser(interpolation=None)
    ini.read_string(env.get_template("config/soularr.ini.j2").render(**ctx))
    return ini


def test_soularr_deletes_each_search_it_reads():
    # fact: k8s/roles/slskd/CLAUDE.md#Traps
    assert _soularr_ini().getboolean("Slskd", "delete_searches") is True
