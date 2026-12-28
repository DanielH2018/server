#!/usr/bin/env python3
"""Extra unattended-upgrades origins must use Origins-Pattern's `key=value` form.

unattended-upgrades accepts two spellings for "which repos may be upgraded automatically",
and one of them fails silently against a repo that publishes no `Suite:` field:

  Unattended-Upgrade::Allowed-Origins::  "gh:stable"                  # legacy
  Unattended-Upgrade::Origins-Pattern::  "origin=gh,codename=stable"  # key=value

`get_allowed_origins_legacy` in /usr/bin/unattended-upgrade rewrites every Allowed-Origins
entry to `o=X,a=Y`, so the second half can only ever match a package file's `archive`. The
GitHub CLI repo has none — measured on daniel-box via python-apt, its package file
reads origin='gh', archive='', codename='stable'. `gh:stable` therefore matched nothing and
upgraded nothing, while `apt-config dump` listed it and the drop-in read as correct.

That is the failure this test exists to catch: the legacy form is not wrong at parse time, at
render time, or at deploy time. It is wrong only in what it silently declines to upgrade, which
nothing else in the repo can see.

The distro's own 50unattended-upgrades still uses Allowed-Origins for the security pockets and
is not ours to change; this covers only the extras we add.

Run: uv run pytest hosts/tests/host_config/test_unattended_origins_pattern.py
"""

import fnmatch
import re

import pytest
from homelab_repo_sign import COMPONENT, SUITE
from lib import yaml_fast
from lib.json_types import as_object
from lib.repo_paths import HOSTS_SHARED_VARS
from _host_packages import HOSTS, shipped_text

DROP_IN = "/etc/apt/apt.conf.d/52unattended-upgrades-local"

VAR = "unattended_upgrades_origins_patterns"
# `origin=gh`, `archive=${distro_codename}-updates`, `n=stable` — a matcher, `=`, a value.
TOKEN_RE = re.compile(r"^[a-z]+=[^=,]+$")


def patterns() -> list[str]:
    shared: dict = as_object(
        yaml_fast.safe_load(HOSTS_SHARED_VARS.read_text()), "hosts/vars.yml"
    )
    value = shared[VAR]
    assert isinstance(value, list), f"{VAR} must be a list, got {type(value).__name__}"
    return value


# The release field each matcher reads in match_whitelist_string, /usr/bin/unattended-upgrade. A
# matcher beyond these raises UnknownMatcherError, which only the daily timer's log shows.
MATCHER_FIELDS = {
    "o": "origin",
    "origin": "origin",
    "l": "label",
    "label": "label",
    "a": "archive",
    "suite": "archive",
    "archive": "archive",
    "c": "component",
    "component": "component",
    "site": "site",
    "n": "codename",
    "codename": "codename",
}
HOMELAB = {
    "origin": SUITE,
    "label": SUITE,
    "archive": SUITE,
    "component": COMPONENT,
    "site": "10.0.0.215",
    "codename": SUITE,
}
REGULAR_UPDATES = {
    "origin": "Ubuntu",
    "label": "Ubuntu",
    "archive": "noble-updates",
    "component": "main",
    "site": "ports.ubuntu.com",
    "codename": "noble",
}

CHROME = {
    "origin": "Google LLC",
    "label": "Google",
    "archive": "stable",
    "component": "main",
    "site": "dl.google.com",
    "codename": "stable",
}


def matches(pattern: str, release: dict[str, str]) -> bool:
    """Whether unattended-upgrade's match_whitelist_string accepts `release` for `pattern`."""
    filled = pattern.replace("${distro_id}", "Ubuntu").replace(
        "${distro_codename}", "noble"
    )
    return all(
        fnmatch.fnmatch(release[MATCHER_FIELDS[key]], value)
        for key, value in (token.split("=", 1) for token in filled.split(","))
    )


def shipped_patterns(host: str) -> list[str]:
    """The Origins-Pattern entries of `host`'s rendered drop-in."""
    return re.findall(
        r'^Unattended-Upgrade::Origins-Pattern:: "(.*)";$',
        shipped_text(host, DROP_IN),
        re.MULTILINE,
    )


@pytest.mark.parametrize("host", HOSTS)
def test_each_host_ships_the_regular_updates_pocket(host: str):
    assert any(matches(p, REGULAR_UPDATES) for p in shipped_patterns(host))


def test_the_host_that_ships_chromes_source_upgrades_it_and_not_another_suite():
    shipped = shipped_patterns("daniel-box")
    assert any(matches(p, CHROME) for p in shipped)
    assert not any(matches(p, {**CHROME, "codename": "beta"}) for p in shipped)


# The updater alone moves homelab-*.
@pytest.mark.parametrize("host", HOSTS)
def test_no_shipped_pattern_reaches_the_homelab_repository(host: str):
    assert not [p for p in shipped_patterns(host) if matches(p, HOMELAB)]


@pytest.mark.parametrize(
    "pattern",
    [
        "o=homelab",
        "l=homelab",
        "o=homelab,a=homelab",
        "a=home*",
        "n=homelab",
        "site=10.0.0.215",
        "origin=*",
    ],
)
def test_a_pattern_that_names_the_repository_by_any_matcher_is_found(pattern):
    assert matches(pattern, HOMELAB)


@pytest.mark.parametrize("pattern", patterns())
def test_pattern_tokens_are_well_formed(pattern: str):
    for token in pattern.split(","):
        assert TOKEN_RE.match(token), (
            f"malformed token {token!r} in {pattern!r}: write key=value, as in "
            "'origin=gh,codename=stable', never the legacy `origin:archive`"
        )
        matcher = token.split("=", 1)[0]
        assert matcher in MATCHER_FIELDS, (
            f"unknown matcher {matcher!r} in {pattern!r}; unattended-upgrade raises "
            f"UnknownMatcherError on anything outside {sorted(MATCHER_FIELDS)}"
        )
