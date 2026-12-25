#!/usr/bin/env python3
"""The edge, DNS and fast lane images keep one Renovate PR each; other denied images batch.

The two denylist rules in renovate.json group a week's bumps across the denied roles into one PR.
A later rule gives traefik, authelia, crowdsec, Pi-hole and unbound back their per-image
`{{depName}}` group, because a regression in one of them takes down every route or LAN DNS.
It does the same for Grafana, CouchDB and Vaultwarden, so a batch cannot hold their fixes.
Later rules win in Renovate, so that rule must follow both denylist rules. Its files must stay
inside theirs, or the `k8s_autodeploy: false` marker lands on an eligible role's PR. Each
package it names must be pinned in one of its files, or a moved pin silently rejoins the batch.

Run: uv run pytest tests/deploy/test_renovate_edge_images_stay_one_per_pr.py
"""

import json
import re

from _helpers import REPO
from test_renovate_automerge_follows_the_autodeploy_denylist import (
    DOCKERFILE_MANUAL_GROUP_PREFIX,
    MANUAL_GROUP_PREFIX,
    find_rule,
)

_RENOVATE = REPO / "renovate.json"

EDGE_GROUP_PREFIX = "k8s image {{depName}} (manual — k8s_autodeploy: false"

KNOWN_EDGE_PACKAGES = frozenset(
    {
        "authelia/authelia",
        "couchdb",
        "crowdsecurity/crowdsec",
        "grafana/grafana",
        "klutchell/unbound",
        "pihole/pihole",
        "traefik",
        "vaultwarden/server",
    }
)


def is_pinned(package: str, text: str) -> bool:
    """True when an `_image:` key or a `FROM` line of `text` pins `package` by tag or digest."""
    return (
        re.search(rf"(_image:|^FROM)\s*{re.escape(package)}[:@]", text, re.M)
        is not None
    )


def edge_rule_problems(rules: list[dict], file_texts: dict[str, str]) -> list[str]:
    """Every way the edge rule fails to keep its images out of the batch. Empty means none.

    Args:
      rules: the parsed `packageRules`.
      file_texts: the content of the files each path the edge rule lists matches, keyed by
        that path.
    """
    denylist = [
        find_rule(rules, prefix)
        for prefix in (MANUAL_GROUP_PREFIX, DOCKERFILE_MANUAL_GROUP_PREFIX)
    ]
    edge_at, edge = find_rule(rules, EDGE_GROUP_PREFIX)
    problems = []
    if edge_at < max(at for at, _ in denylist):
        problems.append(
            "the edge rule precedes a denylist rule, so the batch groupName overrides it"
        )
    denied = {path for _, rule in denylist for path in rule["matchFileNames"]}
    outside = sorted(set(edge.get("matchFileNames", [])) - denied)
    if outside:
        problems.append(f"the edge rule lists files outside the denylist: {outside}")
    for package in edge.get("matchPackageNames", []):
        if not any(
            is_pinned(package, file_texts.get(p, "")) for p in edge["matchFileNames"]
        ):
            problems.append(f"{package} is pinned in none of the edge rule's files")
    return problems


def _rules() -> list[dict]:
    return json.loads(_RENOVATE.read_text())["packageRules"]


def test_the_edge_rule_names_every_known_edge_package() -> None:
    _, edge = find_rule(_rules(), EDGE_GROUP_PREFIX)
    missing = KNOWN_EDGE_PACKAGES - set(edge["matchPackageNames"])
    assert not missing, sorted(missing)


def test_the_edge_rule_keeps_its_images_out_of_the_batch() -> None:
    rules = _rules()
    _, edge = find_rule(rules, EDGE_GROUP_PREFIX)
    texts = {
        p: "\n".join(f.read_text() for f in REPO.glob(p))
        for p in edge["matchFileNames"]
    }
    problems = edge_rule_problems(rules, texts)
    assert not problems, "\n".join(problems)


_MANUAL = {
    "groupName": MANUAL_GROUP_PREFIX + ", so a person merges it)",
    "matchFileNames": [
        "roles/traefik/defaults/main.yml",
        "roles/nut/defaults/main.yml",
    ],
}
_DOCKERFILE_MANUAL = {
    "groupName": DOCKERFILE_MANUAL_GROUP_PREFIX + ", so a person merges it)",
    "matchFileNames": ["roles/crowdsec/templates/Dockerfile*.j2"],
}
_EDGE = {
    "groupName": EDGE_GROUP_PREFIX + ", so a person merges it)",
    "matchFileNames": [
        "roles/traefik/defaults/main.yml",
        "roles/crowdsec/templates/Dockerfile*.j2",
    ],
    "matchPackageNames": ["traefik", "crowdsecurity/crowdsec"],
    "groupSingleUpdates": True,
}
_TEXTS = {
    "roles/traefik/defaults/main.yml": "traefik_k8s_image: traefik:v3.7.13@sha256:ab\n",
    "roles/crowdsec/templates/Dockerfile*.j2": "# x\nFROM crowdsecurity/crowdsec:v1@sha256:ab\n",
}


def test_an_edge_rule_after_the_denylist_inside_its_files_is_clean() -> None:
    assert edge_rule_problems([_MANUAL, _DOCKERFILE_MANUAL, _EDGE], _TEXTS) == []


def test_an_edge_rule_before_the_denylist_or_outside_its_files_is_flagged() -> None:
    stray = _EDGE | {
        "matchFileNames": [
            "roles/traefik/defaults/main.yml",
            "roles/docs/defaults/main.yml",
        ],
        "matchPackageNames": ["traefik", "pihole/pihole"],
    }
    problems = edge_rule_problems([_MANUAL, stray, _DOCKERFILE_MANUAL], _TEXTS)
    assert len(problems) == 3, problems
    assert "precedes" in problems[0]
    assert "outside the denylist" in problems[1]
    assert "pihole/pihole is pinned in none" in problems[2]
