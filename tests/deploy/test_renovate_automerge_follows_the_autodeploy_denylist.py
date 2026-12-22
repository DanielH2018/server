#!/usr/bin/env python3
"""Renovate automerges a k8s image bump only for a role whose flag allows auto-deploy.

renovate.json automerges image bumps under `k8s/roles/**`, and `promote` applies what merges.
Two later `automerge: false` rules hold out every role declaring `k8s_autodeploy: false`, and
`scripts/dev/autodeploy_renovate_paths.py` writes the paths of both. This guard is the CI
backstop for a commit that skipped its prek hook. It also pins what the generator does not
write: each rule's position, its managers and its `automerge: false`, all of which are
load-bearing because later rules win in Renovate.

`k8s/vars.yml` is in the image rule only while every `_image:` pin it holds belongs to denied
roles, because `promote` re-renders every role reading the key with no denylist check. The census
below reads each pin's Jinja readers out of the role trees and asserts they are all denied. A pin
no role reads fails too: an unmappable pin must not pass as "not eligible".

Run: uv run pytest tests/deploy/test_renovate_automerge_follows_the_autodeploy_denylist.py
"""

import json
import re
from pathlib import Path

import pytest
from lib import yaml_fast

from _autodeploy import _denylist
from _helpers import REPO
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
from _role_census import role_dirs

# The manual rule must FOLLOW the automerge rules and PRECEDE the first per-package manual rule: the
# CrowdSec bouncer plugin pin shares traefik's defaults/main.yml and its own rule must keep the last
# word on its group name.
AUTOMERGE_GROUP = "k8s image {{depName}}"
DIGEST_UPDATE_TYPES = ["digest", "pinDigest"]
FIRST_PER_PACKAGE_MANUAL_GROUP_PREFIX = "crowdsec bouncer plugin (manual"

_K8S_ROLES = REPO / "k8s" / "roles"

KNOWN_GROUP_VARS_PINS = frozenset({"crowdsec_k8s_image"})

# A Jinja reference, not a mention in a comment.
_JINJA_REF_PREFIX = r"\{[{%][^}%]*\b"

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


def group_vars_image_pins(text: str) -> set[str]:
    """Every top-level `*_image:` key in a group_vars document."""
    data = as_object(yaml_fast.safe_load(text) or {}, "group_vars")
    return {k for k in data if str(k).endswith("_image")}


def roles_reading(var: str, roles_dir: Path = _K8S_ROLES) -> set[str]:
    """The k8s roles whose files reference `var` from inside a Jinja tag or a builder's `ctx[...]`."""
    jinja = re.compile(_JINJA_REF_PREFIX + re.escape(var) + r"\b")
    builder = re.compile(r"""ctx\[["']""" + re.escape(var) + r"""["']\]""")
    readers: set[str] = set()
    for role in role_dirs(roles_dir):
        for f in role.rglob("*"):
            if not f.is_file():
                continue
            if f.suffix == ".py":
                pattern = builder
            elif f.suffix in {".j2", ".yml", ".yaml"}:
                pattern = jinja
            else:
                continue
            if pattern.search(f.read_text(errors="replace")):
                readers.add(role.name)
                break
    return readers


def group_vars_pin_problems(
    readers_by_pin: dict[str, set[str]], denylist: set[str]
) -> list[str]:
    """Every group_vars image pin some eligible role reads, or no role reads. Empty means none.

    Pure over `{pin: reader roles}` so the red half of the pair below can hand it a pin an
    eligible role reads without editing the tree.
    """
    problems: list[str] = []
    for pin, readers in sorted(readers_by_pin.items()):
        if not readers:
            problems.append(
                f"{pin} in {K8S_VARS_REL} is read by no k8s role — an unmappable pin cannot be "
                "argued as denied; find its reader or move it"
            )
            continue
        eligible = sorted(readers - denylist)
        if eligible:
            problems.append(
                f"{pin} in {K8S_VARS_REL} is read by auto-deployable role(s) {eligible}, so the "
                "manual rule's group_vars entry would hold an eligible bump too — move the pin "
                "into the role's defaults or deny the role"
            )
    return problems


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


def test_every_group_vars_image_pin_belongs_to_denied_roles() -> None:
    pins = group_vars_image_pins(K8S_VARS.read_text())
    assert KNOWN_GROUP_VARS_PINS <= pins, sorted(KNOWN_GROUP_VARS_PINS - pins)
    problems = group_vars_pin_problems({p: roles_reading(p) for p in pins}, _denylist())
    assert not problems, "\n".join(problems)


_DENYLIST = {"authelia", "traefik"}


def test_a_group_vars_pin_read_only_by_denied_roles_is_clean() -> None:
    assert (
        group_vars_pin_problems({"x_image": {"authelia", "traefik"}}, _DENYLIST) == []
    )


def test_a_group_vars_pin_an_eligible_role_reads_is_flagged() -> None:
    problems = group_vars_pin_problems({"x_image": {"authelia", "sonarr"}}, _DENYLIST)
    assert len(problems) == 1 and "['sonarr']" in problems[0], problems


def test_a_group_vars_pin_no_role_reads_is_flagged() -> None:
    problems = group_vars_pin_problems({"x_image": set()}, _DENYLIST)
    assert len(problems) == 1 and "read by no k8s role" in problems[0], problems


def test_the_jinja_reference_census_ignores_a_comment(tmp_path: Path) -> None:
    """sonarr's defaults cite crowdsec_k8s_image in a comment and must not count as a reader."""
    (tmp_path / "reader" / "templates").mkdir(parents=True)
    (tmp_path / "reader" / "templates" / "d.yaml.j2").write_text(
        "image: {{ x_image }}\n"
    )
    (tmp_path / "citer" / "defaults").mkdir(parents=True)
    (tmp_path / "citer" / "defaults" / "main.yml").write_text(
        "# see x_image in group_vars\n"
    )
    assert roles_reading("x_image", tmp_path) == {"reader"}


def test_a_builder_reading_the_pin_from_ctx_counts_as_a_reader(tmp_path: Path) -> None:
    (tmp_path / "built").mkdir()
    (tmp_path / "built" / "builder.py").write_text('image = ctx["x_image"]\n')
    (tmp_path / "citer").mkdir()
    (tmp_path / "citer" / "builder.py").write_text("# the x_image pin\n")
    assert roles_reading("x_image", tmp_path) == {"built"}
