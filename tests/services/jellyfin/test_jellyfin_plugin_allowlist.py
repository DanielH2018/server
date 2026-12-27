#!/usr/bin/env python3
"""Jellyfin's plugin allowlist sweep keeps exactly what the role installs, and nothing else.

`sweep-unlisted-plugins` walks the top-level entries of /config/data/plugins and removes a
`<Name>_<Version>` directory unless `<Name>` is in its KEEP tuple. Two things decide whether
that is safe:

- **KEEP equals the set the installers write.** A name missing from KEEP makes the sweep remove
  a plugin the role installs; a name KEEP carries that no installer writes lets an unmanaged
  plugin survive. Both sides come out of the RENDERED Deployment (`_jellyfin_plugins`) — KEEP and
  each installer's `PLUGIN_DIR` are read off the scripts the pod runs — so another installer
  fails here rather than on the PVC.
- **`configurations/` is never swept.** It holds every plugin's settings, and git holds none of
  them.

Run: uv run pytest tests/services/jellyfin/test_jellyfin_plugin_allowlist.py
"""

import sys

import pytest

from _jellyfin_plugins import (
    INSTALLERS,
    PLUGIN_ROOT,
    SWEEP,
    plugin_constants,
    script,
)
from lib.proc_testing import run


def _installed_names() -> set[str]:
    """The plugin NAME each installer writes, from its rendered `PLUGIN_DIR`.

    `PLUGIN_DIR` folds to `<root>/<Name>_<version>`, and the sweep matches on the name alone, so
    the version is cut back off here.
    """
    names = set()
    for installer in INSTALLERS:
        consts = plugin_constants(script(installer))
        plugin_dir = consts.get("PLUGIN_DIR")
        assert isinstance(plugin_dir, str) and plugin_dir.startswith(
            f"{PLUGIN_ROOT}/"
        ), (
            f"{installer} installs to {plugin_dir!r}, not a directory under {PLUGIN_ROOT}"
        )
        names.add(plugin_dir.rsplit("/", 1)[-1].rsplit("_", 1)[0])
    return names


def _keep(sweep: str) -> tuple[str, ...]:
    keep = plugin_constants(sweep).get("KEEP")
    assert isinstance(keep, tuple), "the sweep no longer assigns a KEEP tuple"
    return keep


def _assert_keep_matches_installers(sweep: str, installed: set[str]) -> None:
    keep = set(_keep(sweep))
    assert keep == installed, (
        f"KEEP and the installers disagree. Installed but not kept: {installed - keep}; the "
        f"sweep would remove those on every start. Kept but not installed: {keep - installed}; "
        f"those are plugins no pin describes, surviving the sweep."
    )


def test_keep_names_every_installer_and_nothing_else():
    _assert_keep_matches_installers(script(SWEEP), _installed_names())


@pytest.mark.parametrize(
    ("what", "drifted"),
    [
        ("an installed plugin dropped from KEEP", {"Intro Skipper"}),
        ("an uninstalled plugin added to KEEP", {"Trakt"}),
    ],
)
def test_the_guard_rejects_a_keep_that_drifts(what, drifted):
    """Red proof: KEEP out of step with the installers must fail, in both directions.

    The drift is applied to the INSTALLED set rather than to the sweep's source, which makes the
    perturbation symmetric: dropping a name is a plugin the sweep would remove, adding one is a
    plugin that survives it.
    """
    installed = _installed_names() ^ drifted
    with pytest.raises(AssertionError):
        _assert_keep_matches_installers(script(SWEEP), installed)


def _run(sweep: str, tmp_path) -> str:
    """The sweep, run for real against `tmp_path` instead of the PVC."""
    assert PLUGIN_ROOT in sweep, (
        "fixture drift: the sweep no longer names its directory"
    )
    done = run(
        [sys.executable, "-c", sweep.replace(PLUGIN_ROOT, str(tmp_path))], check=True
    )
    return done.stdout


@pytest.fixture
def plugins(tmp_path):
    """A plugins directory shaped like the live one, plus the entries the sweep exists for."""
    for name in (
        "configurations",
        "Ani-Sync_4.4.0.0",
        "Intro Skipper_12.0.8.0",
        # Jellyfin's Update Plugins task writes a newer version between restarts; this sweep matches
        # the NAME and keeps both on purpose.
        "Intro Skipper_99.0.0.0",
        "Trakt_30.0.0.0",
        "SSO Authentication_4.0.0.4",
        "tmpk2j9x",
    ):
        (tmp_path / name).mkdir()
    (tmp_path / "configurations" / "IntroSkipper.xml").write_text("<settings/>")
    (tmp_path / "stray.dll").write_text("")
    return tmp_path


def test_the_sweep_removes_only_unlisted_plugin_directories(plugins):
    _run(script(SWEEP), plugins)
    assert sorted(p.name for p in plugins.iterdir()) == [
        "Ani-Sync_4.4.0.0",
        "Intro Skipper_12.0.8.0",
        "Intro Skipper_99.0.0.0",
        "configurations",
        "stray.dll",
    ]
    assert (plugins / "configurations" / "IntroSkipper.xml").exists(), (
        "the sweep reached inside configurations/, which holds every plugin's settings."
    )


def test_a_fresh_volume_is_not_an_error(tmp_path):
    assert "nothing to sweep" in _run(script(SWEEP), tmp_path / "absent")
