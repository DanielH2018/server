#!/usr/bin/env python3
"""The pinned Jellyfin plugin builds must be loadable by the pinned Jellyfin image.

Jellyfin's plugin loader compares a plugin's `targetAbi` against the running server and
refuses anything built for a NEWER server. The rejection is quiet: the plugin directory sits
on disk, `GET /Plugins` does not list it, and Jellyfin starts normally. The rollout succeeds, the
health gate passes, and the only symptom of a lost ani-sync is that watch status stops reaching
AniList. The newest plugin release can target a newer ABI than the pinned image.

Both halves are readable offline: the image tag leads with the server version, and the
`targetAbi` is a role default or leads the release asset's filename. The install step is read out
of the RENDERED Deployment (`_jellyfin_plugins`). Intro Skipper's is in
`test_introskipper_install.py`.

Run: uv run pytest tests/services/jellyfin/test_anisync_pin_matches_server.py
"""

import pytest

from _helpers import image_tag, load_defaults, K8S_ROLES
from _jellyfin_plugins import (
    PLUGIN_ROOT,
    compares_against,
    padded,
    plugin_constants,
    script,
    version_tuple,
)

JELLYFIN = K8S_ROLES / "jellyfin"

INSTALLER = "install-ani-sync"
PLUGIN_NAME = "Ani-Sync"


@pytest.mark.parametrize("plugin", ["anisync", "introskipper"])
def test_the_release_url_carries_the_pinned_version(plugin: str) -> None:
    """A version bump that misses the URL installs the OLD build under the NEW marker.

    The install marker is the directory name, which carries the version. The init container then
    records the new version as installed and never downloads it.
    """
    defaults = load_defaults(JELLYFIN)
    version = defaults[f"jellyfin_k8s_{plugin}_version"]
    url = defaults[f"jellyfin_k8s_{plugin}_url"]
    assert version in url, f"{plugin} pins {version!r}, but its URL is {url}"


@pytest.mark.parametrize(
    ("plugin", "abi_var"),
    [
        # ani-sync declares no `_target_abi` var: its ABI leads its release asset's filename.
        ("anisync", "jellyfin_k8s_anisync_url"),
        ("introskipper", "jellyfin_k8s_introskipper_target_abi"),
    ],
)
def test_the_plugin_target_abi_does_not_exceed_the_server(
    plugin: str, abi_var: str
) -> None:
    # fact: .claude/skills/renovate-prs/SKILL.md#4. Finish the incomplete ones in a worktree
    defaults = load_defaults(JELLYFIN)
    image = defaults["jellyfin_k8s_image"]
    declared = defaults[abi_var].rsplit("/", 1)[-1]
    plugin_abi, server_abi = padded(
        version_tuple(declared, f"{plugin}'s targetAbi"),
        version_tuple(image_tag(image), "the jellyfin image tag"),
    )
    assert plugin_abi <= server_abi, (
        f"{plugin} {declared!r} targets a newer Jellyfin than {image}. The loader rejects it "
        f"silently: the rollout stays green and GET /Plugins omits the plugin. Raise "
        f"jellyfin_k8s_image first, or pin an older plugin release."
    )


def test_the_plugin_lands_where_jellyfin_actually_scans() -> None:
    """Installing to /config/plugins succeeds and does nothing.

    Jellyfin scans `/config/data/plugins` for `<Name>_<Version>` directories. An install anywhere
    else leaves a green rollout, and `GET /Plugins` never lists the plugin. `Ani-Sync` is
    meta.json's name, not ours.
    """
    installer = script(INSTALLER)
    consts = plugin_constants(installer)
    defaults = load_defaults(JELLYFIN)
    version = defaults["jellyfin_k8s_anisync_version"]

    assert consts.get("VERSION") == version
    assert consts.get("PLUGINS") == PLUGIN_ROOT
    assert consts.get("PLUGIN_DIR") == f"{PLUGIN_ROOT}/{PLUGIN_NAME}_{version}"
    assert consts.get("WANT_MD5") == defaults["jellyfin_k8s_anisync_md5"]
    assert compares_against(installer, "WANT_MD5"), "the md5 pin is never compared"
