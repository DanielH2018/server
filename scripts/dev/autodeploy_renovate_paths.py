#!/usr/bin/env python3
"""Write the paths Renovate must not automerge into renovate.json, from each role's flag.

Run: uv run python scripts/dev/autodeploy_renovate_paths.py [--fix]

`promote` and Flux apply every merged image bump, so a role declaring `k8s_autodeploy: false`
must stay out of Renovate's automerge. Two rules in renovate.json hold it out, and this script
writes the `matchFileNames` of both from `lib.k8s_roles.k8s_autodeploy_denylist`:

- the image rule: each denied role's `defaults/main.yml`, and `k8s/vars.yml`, which holds the
  images several roles run. The rule's `matchPackageNames`, written by hand, leaves out an image
  whose roles all auto-deploy.
- the base-image rule: `templates/Dockerfile*.j2` of each denied role that has one, because the
  image rule's manager reads no `FROM` line.

Without a flag it writes nothing and exits 1 when a list is stale. `--fix` writes the lists and
exits 1 if it changed one, which is how the `autodeploy-renovate-paths` prek hook stops the
commit for a re-stage. It edits those two arrays in place, so no other line of the file moves.
"""

import json
import sys
from pathlib import Path

from lib.cli_help import ArgumentParser, error
from lib.k8s_roles import k8s_autodeploy_denylist, role_dirs
from lib.repo_paths import K8S_ROLES, K8S_VARS, REPO

SELF = "scripts/dev/autodeploy_renovate_paths.py"
RENOVATE = REPO / "renovate.json"

# Each rule is found by the fixed prefix of its groupName.
# DECIDED: only these two rules are generated, and the per-package `manual` rules stay hand-written
# (operator, 2026-12-24). Each of those holds its own reason, grouping and schedule, and
# tests/deploy/test_renovate_per_package_manual_rules_carry_the_denylist_marker.py fails when one
# lacks or wrongly carries `k8s_autodeploy: false`.
MANUAL_GROUP_PREFIX = "k8s images (manual — k8s_autodeploy: false"
DOCKERFILE_MANUAL_GROUP_PREFIX = "k8s base images (manual — k8s_autodeploy: false"

K8S_VARS_REL = K8S_VARS.relative_to(REPO).as_posix()
DOCKERFILE_GLOB = "templates/Dockerfile*.j2"


def find_rule(rules: list[dict], group_prefix: str) -> tuple[int, dict]:
    """Index and body of the single rule whose groupName starts with `group_prefix`.

    Raises:
        ValueError: no rule matches, or more than one does.
    """
    hits = [
        (i, r)
        for i, r in enumerate(rules)
        if str(r.get("groupName", "")).startswith(group_prefix)
    ]
    if len(hits) != 1:
        raise ValueError(
            f"expected exactly one rule with groupName starting {group_prefix!r}, "
            f"found {len(hits)}"
        )
    return hits[0]


def rule_paths(roles_dir: Path = K8S_ROLES) -> dict[str, list[str]]:
    """Each generated rule's `matchFileNames`, keyed by the prefix of its groupName."""
    denied = k8s_autodeploy_denylist(roles_dir)
    with_dockerfile = {
        role.name for role in role_dirs(roles_dir) if any(role.glob(DOCKERFILE_GLOB))
    }
    return {
        MANUAL_GROUP_PREFIX: [
            K8S_VARS_REL,
            *(f"k8s/roles/{role}/defaults/main.yml" for role in denied),
        ],
        DOCKERFILE_MANUAL_GROUP_PREFIX: [
            f"k8s/roles/{role}/{DOCKERFILE_GLOB}"
            for role in denied
            if role in with_dockerfile
        ],
    }


def with_paths(text: str, group_prefix: str, paths: list[str]) -> str:
    """renovate.json's `text` with one rule's `matchFileNames` replaced by `paths`.

    Raises:
        ValueError: the rule is missing, or the edit would change anything but its paths.
    """
    want = json.loads(text)
    _, rule = find_rule(want["packageRules"], group_prefix)
    rule["matchFileNames"] = paths

    head, group, tail = text.partition(f'"groupName": "{group_prefix}')
    before, key, old = head.rpartition('"matchFileNames": [')
    entries = ",\n".join(f"        {json.dumps(path)}" for path in paths)
    rest = old.partition("]")[2]
    new = f"{before}{key}\n{entries}\n      ]{rest}{group}{tail}"
    if json.loads(new) != want:
        raise ValueError(
            f"cannot edit the matchFileNames of the rule {group_prefix!r} in place: the key "
            "must come before groupName in that rule"
        )
    return new


def render(text: str, roles_dir: Path = K8S_ROLES) -> str:
    """renovate.json's `text` with every generated list as the roles declare it."""
    for group_prefix, paths in rule_paths(roles_dir).items():
        text = with_paths(text, group_prefix, paths)
    return text


def main(
    argv: list[str] | None = None,
    renovate: Path = RENOVATE,
    roles_dir: Path = K8S_ROLES,
) -> int:
    parser = ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument(
        "--fix",
        action="store_true",
        help="write the lists, then exit 1 if one was stale (the prek hook's mode)",
    )
    args = parser.parse_args(argv)
    text = renovate.read_text()
    try:
        fresh = render(text, roles_dir)
    except ValueError as exc:
        error(str(exc))
        return 1
    if fresh == text:
        return 0
    if args.fix:
        renovate.write_text(fresh)
        print(
            f"rewrote the denied roles' paths in {renovate.name}; stage it and commit"
        )
    else:
        print(
            f"the denied roles' paths in {renovate.name} are stale; "
            f"run `uv run python {SELF} --fix`",
            file=sys.stderr,
        )
    return 1


if __name__ == "__main__":
    sys.exit(main())
