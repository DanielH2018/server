#!/usr/bin/env python3
"""Jellyfin's plugin installers hold their pin on a start where the plugin is already installed.

Jellyfin's own `Update Plugins` scheduled task downloads a newer build of an installed plugin
into its own `<Name>_<Version>` directory, seconds after startup, and the server then loads the
newest one it finds. An installer that exited on `already installed` BEFORE its
superseded-version sweep would leave that unpinned directory in place across every restart,
running a build no checksum verified.

Two behaviours prevent that, and both live on the path where the pinned version is already on the
PVC:

- the superseded sweep runs, removing a sibling directory the pin does not name;
- `autoUpdate: false` is written into the installed plugin's `meta.json`, which is what stops
  `Update Plugins` fetching another one (`InstallationManager.GetAvailablePluginUpdates` skips a
  plugin whose manifest carries it, Jellyfin v10.11.11).

The scripts run for real against a temporary plugins directory. Nothing here reaches the
network: the pinned directory is seeded first, so every installer takes its already-installed
branch.

Each script comes out of the RENDERED Deployment (`_jellyfin_plugins`), which also supplies the
pinned version and the DLL names the seed needs.

Run: uv run pytest tests/services/jellyfin/test_jellyfin_plugin_pins_hold_across_a_restart.py
"""

import json
import sys

import pytest

from _jellyfin_plugins import (
    INSTALLERS,
    PLUGIN_ROOT,
    plugin_constants,
    script,
)
from lib.proc_testing import run


def _plugin_name(installer: str) -> str:
    """The plugin NAME an installer writes, from its rendered `PLUGIN_DIR`."""
    plugin_dir = plugin_constants(installer)["PLUGIN_DIR"]
    assert isinstance(plugin_dir, str), f"PLUGIN_DIR folded to {plugin_dir!r}"
    return plugin_dir.rsplit("/", 1)[-1].rsplit("_", 1)[0]


def _seed(installer: str, plugins) -> str:
    """The pinned plugin, complete, plus the newer directory `Update Plugins` leaves behind."""
    consts = plugin_constants(installer)
    name = _plugin_name(installer)
    version = consts["VERSION"]
    pinned = plugins / f"{name}_{version}"
    pinned.mkdir(parents=True)
    for dll in (consts.get("DLL"), consts.get("DEP_DLL")):
        if dll:
            (pinned / dll).write_text("")
    (pinned / "meta.json").write_text(json.dumps({"name": name, "version": version}))

    newer = plugins / f"{name}_99.0.0.0"
    newer.mkdir()
    (newer / consts["DLL"]).write_text("")
    return name


def _run(installer: str, plugins) -> str:
    """The installer, run for real against `plugins` instead of the PVC."""
    assert PLUGIN_ROOT in installer, (
        "fixture drift: the installer no longer names its directory"
    )
    done = run(
        [sys.executable, "-c", installer.replace(PLUGIN_ROOT, str(plugins))], check=True
    )
    return done.stdout


@pytest.mark.parametrize("container", INSTALLERS)
def test_an_installer_sweeps_a_newer_sibling_it_did_not_install(container, tmp_path):
    installer = script(container)
    pinned = f"{_seed(installer, tmp_path)}_{plugin_constants(installer)['VERSION']}"
    out = _run(installer, tmp_path)

    assert "already installed" in out, (
        f"the installer downloaded instead of taking its already-installed branch: {out}"
    )
    assert sorted(p.name for p in tmp_path.iterdir()) == [pinned], (
        f"a directory the pin does not name survived the sweep. Jellyfin loads the newest "
        f"version it finds, so an unpinned build keeps running behind a green rollout.\n{out}"
    )
    meta = json.loads((tmp_path / pinned / "meta.json").read_text())
    assert meta.get("autoUpdate") is False, (
        f"Jellyfin's `Update Plugins` task downloads an unpinned build again: {meta}"
    )
