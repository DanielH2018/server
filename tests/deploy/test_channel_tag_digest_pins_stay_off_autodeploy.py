#!/usr/bin/env python3
"""A channel-tag-plus-digest `_image:` pin whose regression is expensive stays off auto-deploy.

A pin of the shape `<image>:latest@sha256:<64 hex>` moves only its digest when
Renovate bumps it: the tag text never changes, so the diff carries no version to compare and a
digest resolving to an OLDER release is indistinguishable from one resolving to a newer one.

n8n's group is `automerge: false` and a human reads the PR. On `k8s/roles/*/defaults/main.yml`
the same shape is automerged (renovate.json's digest rule) AND auto-deployable, so there is no
human in it at all. The fence has a second arm: a denied role's bump does not
automerge either (test_renovate_automerge_follows_the_autodeploy_denylist.py), so for an
expensive role a human reads the PR as well as deploying it.

# DECIDED: the class is accepted for the services whose regression is cheap, and fenced by the
# auto-deploy denylist for the ones whose regression is not. Censused 2026-12-10: 3 k8s roles
# carry this pin shape, littlelink, dri-device-plugin and texbrain, because their images publish
# no version tag; no other role pins `:latest`. dri-device-plugin is denied auto-deploy. The two
# that remain eligible are front-ends on `:latest`, where a backwards step costs a
# redeploy. Option 3 in the issue (a CI job resolving each digest to a version) buys a version
# comparison for those two at the price of a network transport nothing else in CI needs;
# option 1's ledger costs a manual append per bump on each automerged pin. Neither is worth it
# at that exposure. What this file makes executable is the FENCE rather than the acceptance:
# an expensive role may not carry an unreadable pin while it is auto-deployable.

Run: uv run pytest tests/deploy/test_channel_tag_digest_pins_stay_off_autodeploy.py
"""

import re

import pytest

from _autodeploy import _denylist, _roles

# Channel tags are mutable: a bump against them can only be a digest, never a version.
_PIN = re.compile(
    r"^\s*\w+_image:\s*[\"']?[^:\"'\s]+:(?:stable|latest|main|edge|nightly|develop)@sha256:[0-9a-f]{64}",
    re.MULTILINE,
)

# The expensive subset: a torrent client mid-transfer. Named, not derived: what a regression costs
# is a judgement no file states.
_EXPENSIVE = frozenset({"qbittorrent"})

_CENSUS_FLOOR = 3


def _pinned_roles() -> set[str]:
    """Every k8s role whose defaults carry a channel-tag-plus-digest `_image:` pin."""
    found = set()
    for role in _roles():
        defaults = role / "defaults/main.yml"
        if defaults.is_file() and _PIN.search(defaults.read_text()):
            found.add(role.name)
    return found


def test_the_census_still_finds_the_pins_it_is_about():
    """Non-vacuity: the shape is still present in the roles' defaults."""
    pinned = _pinned_roles()
    assert len(pinned) >= _CENSUS_FLOOR, sorted(pinned)


def test_a_channel_pin_is_read_as_one():
    """The must-fire half, on the qbittorrent pin shape the fence exists for."""
    assert _PIN.search(
        "qbittorrent_k8s_image: lscr.io/linuxserver/qbittorrent:latest@sha256:"
        + "b" * 64
    )


def test_a_version_pin_is_not_read_as_a_channel_pin():
    """The must-not-fire half: this guard is about pins with NO version in them."""
    assert not _PIN.search(
        "  sonarr_k8s_image: lscr.io/sonarr:4.0.15@sha256:" + "a" * 64
    )
    assert not _PIN.search("  sonarr_k8s_image: lscr.io/sonarr:latest\n")


@pytest.mark.parametrize("role", sorted(_EXPENSIVE))
def test_an_expensive_channel_pin_is_denied_auto_deploy(role):
    """Promote one of these while its pin is unreadable and this fails.

    A digest bump on an auto-deployable role merges and deploys itself, so for these the
    first sign of a downgrade would be the service behaving like an older release. Either keep
    the role denylisted, or pin a version tag a diff can be read against, which takes the
    role out of the census.
    """
    assert role not in _pinned_roles() or role in _denylist(), (
        f"{role} carries a `:<channel>@sha256:` pin, whose bumps automerge with no version in "
        "the diff, and is no longer denied auto-deploy — see the DECIDED marker in this file"
    )
