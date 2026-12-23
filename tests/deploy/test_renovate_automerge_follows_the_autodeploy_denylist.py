#!/usr/bin/env python3
"""Renovate automerges a k8s image bump only for a role whose flag allows auto-deploy.

renovate.json automerges image bumps under `k8s/roles/**`, and `promote` applies what merges.
Two later `automerge: false` rules hold out every role declaring `k8s_autodeploy: false`, and
`scripts/dev/autodeploy_renovate_paths.py` writes the paths of both. This guard is the CI
backstop for a commit that skipped its prek hook. It also pins what the generator does not
write: each rule's position, its managers and its `automerge: false`, all of which are
load-bearing because later rules win in Renovate.

`k8s/vars.yml` is in the image rule because `promote` re-renders every role running a pin it
holds, with no denylist check. The census below finds each pin's roles in the rendered manifests
and asserts that at least one is denied. A pin no role runs fails too.

Run: uv run pytest tests/deploy/test_renovate_automerge_follows_the_autodeploy_denylist.py
"""

import json
from pathlib import Path

import pytest
from lib import yaml_fast

from _autodeploy import _denylist
from _k8s_render import rendered_tags
from dev import autodeploy_renovate_paths as g
from dev import k8s_autodeploy_counts
from dev.autodeploy_renovate_paths import (
    DOCKERFILE_MANUAL_GROUP_PREFIX,
    K8S_VARS_REL,
    MANUAL_GROUP_PREFIX,
    find_rule,
)
from lib.json_types import as_object
from lib.repo_paths import K8S_VARS

# The manual rule must FOLLOW the automerge rules and PRECEDE the first per-package manual rule: the
# CrowdSec bouncer plugin pin shares traefik's defaults/main.yml and its own rule must keep the last
# word on its group name.
AUTOMERGE_GROUP = "k8s image {{depName}}"
DIGEST_UPDATE_TYPES = ["digest", "pinDigest"]
FIRST_PER_PACKAGE_MANUAL_GROUP_PREFIX = "crowdsec bouncer plugin (manual"

# Pins the census must find, each with a role that must be found running it.
KNOWN_SHARED_PINS = {
    "crowdsec_k8s_image": "traefik",
    "k8s_python_image": "gpu-exporter",
}

# Spelled out, because the generator and the check beside it read one derivation.
LOAD_BEARING_PATHS = {
    MANUAL_GROUP_PREFIX: frozenset(
        {
            "k8s/vars.yml",
            "k8s/roles/authelia/defaults/main.yml",
            "k8s/roles/code-server/defaults/main.yml",
            "k8s/roles/traefik/defaults/main.yml",
        }
    ),
    DOCKERFILE_MANUAL_GROUP_PREFIX: frozenset(
        {
            "k8s/roles/code-server/templates/Dockerfile*.j2",
            "k8s/roles/nut/templates/Dockerfile*.j2",
            "k8s/roles/valheim/templates/Dockerfile*.j2",
        }
    ),
}


def shared_pin_roles() -> dict[str, set[str]]:
    """Each `*_image` key of `k8s/vars.yml`, mapped to the roles whose manifests run its image."""
    data = as_object(yaml_fast.safe_load(K8S_VARS.read_text()), K8S_VARS_REL)
    texts = {
        tag: "\n".join(
            text for files in rendered.directories().values() for text in files.values()
        )
        for tag, rendered in rendered_tags().items()
    }
    return {
        key: {tag for tag, text in texts.items() if str(ref) in text}
        for key, ref in data.items()
        if key.endswith("_image")
    }


def shared_pin_problems(
    roles_by_pin: dict[str, set[str]], denylist: set[str]
) -> list[str]:
    """Every shared image pin that no denied role runs. Empty means none."""
    return [
        f"{pin} in {K8S_VARS_REL} is run by {sorted(roles) or 'no role'}, none of them denied, so "
        "the manual rule holds its bump for nothing"
        for pin, roles in sorted(roles_by_pin.items())
        if not roles & denylist
    ]


def _rules() -> list[dict]:
    return json.loads(g.RENOVATE.read_text())["packageRules"]


def test_the_committed_paths_are_what_the_roles_flags_derive() -> None:
    assert g.main([]) == 0


@pytest.mark.parametrize("group_prefix", LOAD_BEARING_PATHS)
def test_each_rule_names_the_load_bearing_paths(group_prefix: str) -> None:
    _, rule = find_rule(_rules(), group_prefix)
    assert LOAD_BEARING_PATHS[group_prefix] <= set(rule["matchFileNames"])


@pytest.mark.parametrize("group_prefix", LOAD_BEARING_PATHS)
def test_a_path_missing_from_a_rule_is_flagged_and_fix_restores_it(
    group_prefix: str, tmp_path: Path
) -> None:
    committed = g.RENOVATE.read_text()
    paths = g.rule_paths()[group_prefix]
    scratch = tmp_path / "renovate.json"
    scratch.write_text(g.with_paths(committed, group_prefix, paths[:-1]))
    assert g.main([], renovate=scratch) == 1
    assert g.main(["--fix"], renovate=scratch) == 1
    assert scratch.read_text() == committed
    assert g.main(["--fix"], renovate=scratch) == 0


def _declare(roles: Path, role: str, autodeploy: bool) -> None:
    defaults = roles / role / "defaults" / "main.yml"
    defaults.parent.mkdir(parents=True, exist_ok=True)
    defaults.write_text(
        f"k8s_autodeploy: {json.dumps(autodeploy)}\nk8s_autodeploy_reason: a reason\n"
    )


def test_flipping_a_roles_flag_moves_its_paths(tmp_path: Path) -> None:
    """authelia's stray Dockerfile is outside `templates/`, where no build renders from."""
    _declare(tmp_path, "authelia", False)
    _declare(tmp_path, "sonarr", True)
    for dockerfile in (
        "authelia/files/Dockerfile.j2",
        "sonarr/templates/Dockerfile-runners.j2",
    ):
        (tmp_path / dockerfile).parent.mkdir()
        (tmp_path / dockerfile).write_text("FROM a\n")
    authelia = ["k8s/vars.yml", "k8s/roles/authelia/defaults/main.yml"]
    assert g.rule_paths(tmp_path) == {
        MANUAL_GROUP_PREFIX: authelia,
        DOCKERFILE_MANUAL_GROUP_PREFIX: [],
    }
    _declare(tmp_path, "sonarr", False)
    assert g.rule_paths(tmp_path) == {
        MANUAL_GROUP_PREFIX: [*authelia, "k8s/roles/sonarr/defaults/main.yml"],
        DOCKERFILE_MANUAL_GROUP_PREFIX: ["k8s/roles/sonarr/templates/Dockerfile*.j2"],
    }


def test_an_edit_that_would_reach_another_rule_is_refused() -> None:
    rules = [
        {"matchFileNames": ["a"], "groupName": "other"},
        {"groupName": MANUAL_GROUP_PREFIX + ")"},
    ]
    text = json.dumps({"packageRules": rules}, ensure_ascii=False)
    with pytest.raises(ValueError, match="in place"):
        g.with_paths(text, MANUAL_GROUP_PREFIX, ["b"])


def test_a_missing_rule_fails_rather_than_passing_over_nothing() -> None:
    with pytest.raises(ValueError, match="expected exactly one rule"):
        find_rule([{"groupName": AUTOMERGE_GROUP}], MANUAL_GROUP_PREFIX)


@pytest.mark.parametrize(
    ("group_prefix", "manager"),
    [
        (MANUAL_GROUP_PREFIX, "custom.regex"),
        (DOCKERFILE_MANUAL_GROUP_PREFIX, "dockerfile"),
    ],
)
def test_each_rule_stops_automerge_for_every_update_type(
    group_prefix: str, manager: str
) -> None:
    _, rule = find_rule(_rules(), group_prefix)
    assert rule.get("automerge") is False
    assert "matchUpdateTypes" not in rule, (
        "an update type the rule does not name falls back to the automerge rules above it"
    )
    assert rule.get("matchManagers") == [manager]


def test_the_landers_denylist_output_is_the_list_this_rule_reads(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert k8s_autodeploy_counts.main(["--denylist"]) == 0
    assert set(capsys.readouterr().out.strip().split(",")) == _denylist()


def test_the_landers_denylist_output_is_empty_when_the_derivation_raises(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert k8s_autodeploy_counts.print_denylist(tmp_path) == 1
    assert capsys.readouterr().out == ""


def test_the_manual_rule_sits_between_the_automerge_rules_and_the_per_package_manual_rules() -> (
    None
):
    rules = _rules()
    manual_at, _ = find_rule(rules, MANUAL_GROUP_PREFIX)
    automerge_at = next(
        i for i, r in enumerate(rules) if r.get("groupName") == AUTOMERGE_GROUP
    )
    digest_at = next(
        i
        for i, r in enumerate(rules)
        if r.get("matchUpdateTypes") == DIGEST_UPDATE_TYPES
    )
    first_per_package_at, _ = find_rule(rules, FIRST_PER_PACKAGE_MANUAL_GROUP_PREFIX)
    assert automerge_at < manual_at, (
        "the manual rule must follow the per-service automerge rule it overrides"
    )
    assert digest_at < manual_at, (
        "the manual rule must follow the digest automerge rule it overrides"
    )
    assert manual_at < first_per_package_at, (
        "the manual rule must precede the per-package manual rules, which override its groupName"
    )


def test_the_base_image_rule_follows_the_denylist_rule() -> None:
    """Kept beside the rule it extends, so the two marker rules read as one boundary."""
    rules = _rules()
    manual_at, _ = find_rule(rules, MANUAL_GROUP_PREFIX)
    dockerfile_at, _ = find_rule(rules, DOCKERFILE_MANUAL_GROUP_PREFIX)
    assert dockerfile_at == manual_at + 1


def test_the_manual_rule_is_scoped_to_container_images() -> None:
    """The bouncer plugin pin shares traefik's defaults/main.yml; this rule must not claim it."""
    _, rule = find_rule(_rules(), MANUAL_GROUP_PREFIX)
    assert rule.get("matchDatasources") == ["docker"]


def test_a_denied_role_runs_every_shared_image_pin() -> None:
    roles_by_pin = shared_pin_roles()
    for pin, role in KNOWN_SHARED_PINS.items():
        assert role in roles_by_pin[pin], (pin, sorted(roles_by_pin[pin]))
    problems = shared_pin_problems(roles_by_pin, _denylist())
    assert not problems, "\n".join(problems)


def test_a_shared_pin_one_denied_role_runs_is_clean() -> None:
    assert shared_pin_problems({"x_image": {"authelia", "sonarr"}}, {"authelia"}) == []


@pytest.mark.parametrize("roles", [{"sonarr"}, set()])
def test_a_shared_pin_no_denied_role_runs_is_flagged(roles: set[str]) -> None:
    assert len(shared_pin_problems({"x_image": roles}, {"authelia"})) == 1
