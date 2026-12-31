#!/usr/bin/env python3
"""A channel-tag-plus-digest `_image:` pin whose regression is expensive stays off auto-deploy.

A pin of the shape `<image>:latest@sha256:<64 hex>` moves only its digest when
Renovate bumps it: the tag text never changes, so the diff carries no version to compare and a
digest resolving to an OLDER release is indistinguishable from one resolving to a newer one.

n8n's group is `automerge: false` and a human reads the PR. For any other pin on
`k8s/roles/*/defaults/main.yml`, the same shape is automerged (renovate.json's digest rule) AND auto-deployable, so there is no
human in it at all. The fence has a second arm: a denied role's bump does not
automerge either (test_renovate_automerge_follows_the_autodeploy_denylist.py), so for an
expensive role a human reads the PR as well as deploying it.

# DECIDED: the class is accepted for the services whose regression is cheap, and fenced by the
# auto-deploy denylist for the ones whose regression is not, because an image that publishes no
# version tag has no better pin.

Run: uv run pytest tests/deploy/test_channel_tag_digest_pins_stay_off_autodeploy.py
"""

import re

import pytest

from _autodeploy import _denylist, _roles

# A channel tag holds no digit, so a bump against it can only be a digest, never a version.
_PIN = re.compile(
    r"^\s*\w+_image:\s*[\"']?[^:\"'\s]+:[a-z-]+@sha256:[0-9a-f]{64}",
    re.MULTILINE,
)

# Named, not derived: what a regression costs is a judgement no file states.
_ACCEPTED = frozenset({"freshrss", "littlelink", "texbrain"})
_FENCED = frozenset({"dri-device-plugin", "karakeep", "n8n"})


@pytest.mark.parametrize(
    ("line", "is_channel"),
    [
        ("qbittorrent_k8s_image: lscr.io/qbittorrent:latest@sha256:", True),
        ("karakeep_k8s_image: ghcr.io/karakeep-app/karakeep:release@sha256:", True),
        ("  sonarr_k8s_image: lscr.io/sonarr:4.0.15@sha256:", False),
        ("  sonarr_k8s_image: lscr.io/sonarr:latest\n#", False),
    ],
    ids=["latest", "release", "version-tag", "no-digest"],
)
def test_a_channel_pin_is_read_as_one(line: str, is_channel: bool) -> None:
    assert bool(_PIN.search(line + "b" * 64)) is is_channel


def test_every_channel_pin_is_fenced_or_accepted_by_name() -> None:
    """A new channel pin, or a fenced role that turns auto-deployable, needs the judgement above."""
    pinned = {
        role.name
        for role in _roles()
        if (defaults := role / "defaults/main.yml").is_file()
        and _PIN.search(defaults.read_text())
    }
    denied = _denylist()
    assert (pinned - denied, pinned & denied) == (_ACCEPTED, _FENCED), (
        "a `:<channel>@sha256:` pin's bumps automerge on an auto-deployable role with no version "
        "in the diff: deny the role, pin a version tag, or accept it here by name; see the "
        "DECIDED marker in this file"
    )
