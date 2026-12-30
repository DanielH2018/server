#!/usr/bin/env python3
"""Guard that a role which auto-deploys and builds its image still has its base image automerged.

The automerge rules for images match the custom.regex `_image:` pins alone. A role that moves
its pin into a Dockerfile's `FROM` line leaves them, and its bumps then wait for a hand merge
with no check failing. So each `k8s_autodeploy: true` role with a Dockerfile is either matched
by an automerge rule or named below with the reason it is not.

Run: uv run pytest scripts/tests/test_renovate_base_image_automerge.py
"""

import re

from _ratchet_census import tracked_files
from _renovate import _PACKAGE_RULES, _REPO, _resolve_setting
from lib.facts.pins import split_image_ref
from lib.k8s_roles import k8s_autodeploy_denylist

NOT_AUTOMERGED = {
    "home-assistant": "its restart belongs at night, so the Renovate agent lands the bump",
    "homelab-mcp": "a python base, which the python lockstep rule holds for a hand merge",
    "ical-proxy": "a python base, which the python lockstep rule holds for a hand merge",
    "lidarr": "a develop channel, whose migrated database does not downgrade",
    "sonarr": "a develop channel, whose migrated database does not downgrade",
}

_DOCKERFILE = re.compile(r"^k8s/roles/(?P<role>[^/]+)/templates/Dockerfile[^/]*\.j2$")
_FROM = re.compile(r"^FROM\s+(\S+)", re.MULTILINE)
UPDATE_TYPES = ("minor", "patch", "digest")


def _base_pins() -> dict[str, list[tuple[str, str]]]:
    """Each auto-deploying role with a Dockerfile, mapped to its (file, base image) pins."""
    denied = set(k8s_autodeploy_denylist())
    pins: dict[str, list[tuple[str, str]]] = {}
    for path in tracked_files("k8s/roles"):
        found = _DOCKERFILE.match(path)
        if not found or found["role"] in denied:
            continue
        for ref in _FROM.findall((_REPO / path).read_text(encoding="utf-8")):
            if parts := split_image_ref(ref):
                pins.setdefault(found["role"], []).append((path, parts[0]))
    return pins


def _not_automerged(
    pins: dict[str, list[tuple[str, str]]], rules: list[dict]
) -> set[str]:
    return {
        role
        for role, bases in pins.items()
        for path, image in bases
        for update in UPDATE_TYPES
        if _resolve_setting(
            "automerge", image, path, update, "docker", rules, manager="dockerfile"
        )
        is not True
    }


def test_an_auto_deploying_built_image_automerges_unless_named() -> None:
    assert _not_automerged(_base_pins(), _PACKAGE_RULES) == set(NOT_AUTOMERGED)


def test_a_built_image_no_dockerfile_rule_reaches_is_flagged() -> None:
    rules = [r for r in _PACKAGE_RULES if r.get("matchManagers") != ["dockerfile"]]
    assert "radarr" in _not_automerged(_base_pins(), rules)


def test_an_automerged_base_image_waits_for_no_release_age() -> None:
    """lscr.io dates no release, so a minimum age would hold the PR forever."""
    pins = _base_pins()
    for role in set(pins) - set(NOT_AUTOMERGED):
        for path, image in pins[role]:
            for update in UPDATE_TYPES:
                age = _resolve_setting(
                    "minimumReleaseAge",
                    image,
                    path,
                    update,
                    "docker",
                    manager="dockerfile",
                )
                assert age is None, (role, update, age)
