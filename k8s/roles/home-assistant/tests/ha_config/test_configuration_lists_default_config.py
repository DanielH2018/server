"""configuration.yaml loads every integration default_config would, except the discovery five.

The recorded manifest belongs to one monthly HA release, so a bump of the pinned image to another
month fails here until someone re-derives it. That stops a landed bump from leaving a new
default_config dependency unloaded. A bug-fix release of the same month passes, so a dependency
added in one goes unnoticed until the next monthly release.
"""

import re
from pathlib import Path

import yaml

ROLE = Path(__file__).resolve().parents[2]

MANIFEST_VERSION = "2026.12.3"
MANIFEST_DEPENDENCIES = frozenset(
    {
        "assist_pipeline",
        "bluetooth",
        "cloud",
        "conversation",
        "dhcp",
        "energy",
        "file",
        "go2rtc",
        "history",
        "homeassistant_alerts",
        "logbook",
        "media_source",
        "mobile_app",
        "my",
        "ssdp",
        "stream",
        "sun",
        "usage_prediction",
        "usb",
        "webhook",
        "zeroconf",
    }
)
UNUSED_UNDER_POD_NETWORKING = frozenset(
    {"bluetooth", "dhcp", "ssdp", "usb", "zeroconf"}
)


def _pinned_ha_version() -> str:
    dockerfile = (ROLE / "templates" / "Dockerfile.j2").read_text()
    match = re.search(
        r"^FROM lscr\.io/linuxserver/homeassistant:(\d+\.\d+\.\d+)-ls\d+",
        dockerfile,
        re.M,
    )
    assert match, "no HA version in the FROM line of templates/Dockerfile.j2"
    return match.group(1)


def same_monthly_release(version: str, other: str) -> bool:
    """Whether two `<year>.<month>.<patch>` versions share their year and month."""
    return version.split(".")[:2] == other.split(".")[:2]


def _configured_domains() -> set[str]:
    class _Loader(yaml.SafeLoader):
        pass

    _Loader.add_multi_constructor("!", lambda loader, suffix, node: None)
    config = yaml.load(
        (ROLE / "files" / "configuration.yaml").read_text(), Loader=_Loader
    )
    return set(config)


def test_recorded_manifest_matches_the_pinned_monthly_release():
    version = _pinned_ha_version()
    assert same_monthly_release(version, MANIFEST_VERSION), (
        f"HA is pinned at {version}, but the default_config manifest was recorded at "
        f"{MANIFEST_VERSION}. Read the dependencies from https://raw.githubusercontent.com/"
        f"home-assistant/core/{version}/homeassistant/components/default_config/manifest.json, "
        "update MANIFEST_DEPENDENCIES and MANIFEST_VERSION, and add any new dependency to "
        "files/configuration.yaml."
    )


def test_configuration_loads_every_dependency_but_the_discovery_five():
    configured = _configured_domains()
    assert MANIFEST_DEPENDENCIES - UNUSED_UNDER_POD_NETWORKING <= configured
    assert not UNUSED_UNDER_POD_NETWORKING & configured
