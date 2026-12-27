#!/usr/bin/env python3
"""Tests for land_tags.py -- deriving deploy tags from a merged PR's own file list.

The failure this guards is a SILENTLY NARROWED tag list. `gh pr view --json files`
paginates at 100, so a large PR returns a truncated list that looks complete, and the
deploy then covers a subset of what merged while every check reads green. That is the
"a derivation can narrow the list it replaces" class, and it is invisible from the
passing side -- so every rule here has a reject half.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_tags.py
"""

import pytest


from deploy_tools.land_lib import land_tags

# A fixture, not live inventory, so retiring a service does not fail these derivation tests.
_DECLARED = frozenset(
    {
        "artifacts",
        "autofix-bridge",
        "docs",
        "dozzle",
        "headlamp",
        "home-assistant",
        "homepage",
        "jellyfin",
        "karakeep",
        "media-volume",
        "monitor-bridge",
        "n8n",
        "n8n-images",
        "netpol-baseline",
        "peanut",
        "prowlarr",
        "qbittorrent",
        "radarr",
        "sonarr",
        "terraria-stats",
        "traefik",
        "valheim-stats",
        "zigbee2mqtt",
    }
)


@pytest.fixture(autouse=True)
def _pin_declared(monkeypatch):
    """Pin the declared set for every test here, so a service retirement cannot turn a
    derivation test red for a reason that has nothing to do with the derivation."""
    monkeypatch.setattr(land_tags, "declared_tags", lambda: set(_DECLARED))


def test_small_pr_scopes_to_its_services():
    files = [
        "k8s/roles/sonarr/templates/deployment.yaml.j2",
        "k8s/roles/radarr/tasks/main.yml",
        "docs/index.md",
    ]
    tags, source = land_tags.derive(files, changed_files=3)
    assert tags == ["radarr", "sonarr"]
    assert source == "pr"


@pytest.mark.parametrize(
    ("listed", "changed"), [(100, 137), (1, -1)], ids=["cut-short", "no-count"]
)
def test_truncated_file_list_is_flagged_and_falls_back(listed, changed):
    """`land_tags` is handed -1 when `gh` omits the count, which must not read as agreement.

    The tags returned alongside `fallback` are empty on purpose -- a partial list is worse than
    none, because it looks like an answer.
    """
    files = [f"k8s/roles/sonarr/f{i}.yaml" for i in range(listed)]
    tags, source = land_tags.derive(files, changed_files=changed)
    assert source == "fallback"
    assert tags == []


_SONARR_DEFAULTS = "k8s/roles/sonarr/defaults/main.yml"


def _show(texts):
    return lambda ref, path: texts[ref]


def test_a_comment_only_defaults_edit_is_quiet():
    show = _show({"old": "a: 1\n# one\n", "new": "a: 1\n# two\n"})
    quiet = land_tags.comment_only_k8s_defaults([_SONARR_DEFAULTS], "old", "new", show)
    assert quiet == {_SONARR_DEFAULTS}
    assert land_tags.derive([_SONARR_DEFAULTS], 1, quiet=quiet).tags == []


def test_a_real_defaults_edit_is_flagged():
    show = _show({"old": "a: 1\n", "new": "a: 2\n"})
    assert (
        land_tags.comment_only_k8s_defaults([_SONARR_DEFAULTS], "old", "new", show)
        == set()
    )
    assert land_tags.derive([_SONARR_DEFAULTS], 1).tags == ["sonarr"]
